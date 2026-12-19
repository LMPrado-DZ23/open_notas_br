"""Inutilização de NF-e/NFC-e: do pedido ao protocolo, com a faixa única no banco.

Fluxo e por que cada passo está onde está:

1. **CNPJ do certificado** — o pedido é assinado pelo emitente; aceitar CNPJ do corpo deixaria pedir
   inutilização em nome de outro. O certificado é a identidade, o corpo é a intenção;
2. **`UNIQUE` na faixa** — pedir duas vezes a mesma faixa é rejeição 256 e duas histórias para o mesmo fato.
   O banco recusa antes de transmitir;
3. **data UTC** — o `dhRecbto` do retorno e o `ano` do pedido usam o relógio do servidor, não o do cliente;
4. **assina → valida no XSD** — o schema de `inutNFe` exige `Signature`;
5. **transmite e persiste** — guarda `xml_pedido` e o retorno oficial (`proc_inutilizacao`) com protocolo.

`cStat 102` é homologação. `256` (já inutilizado) não é falha nossa, e também não é homologação nova: é
devolvido como já registrado, com o motivo do autorizador.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import servicos_soap
from app.core.idempotencia import travar
from app.db.models.invoice import NfeInutilizacao
from app.nfe.inutilizacao import (
    CSTAT_HOMOLOGADA,
    NS,
    Inutilizacao,
    assinar_inutilizacao,
    interpretar_retorno,
    montar_inut_nfe,
    montar_inutilizacao,
    validar_inut_nfe,
)
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe

#: 256 = "número já inutilizado": não é erro fatal, é o mesmo fato já registrado.
CSTAT_JA_INUTILIZADO = "256"


@dataclass(frozen=True, slots=True)
class ResultadoInutilizacaoRegistrada:
    """Desfecho já materializado: a rota responde com isto, sem tocar no ORM depois do commit."""

    cuf: str
    ano: str
    serie: str
    numero_inicial: str
    numero_final: str
    cstat: str | None
    motivo: str | None
    protocolo: str | None

    @property
    def homologada(self) -> bool:
        return self.cstat == CSTAT_HOMOLOGADA


class FaixaJaInutilizada(Exception):
    """A faixa já foi pedida por este emitente; repetir só cria lixo."""

    def __init__(self, registro: NfeInutilizacao) -> None:
        super().__init__(
            f"faixa {registro.serie}/{registro.numero_inicial}-{registro.numero_final} "
            f"já inutilizada (cStat {registro.cstat})"
        )
        self.registro = registro


class InutilizacaoRecusada(Exception):
    """Autorizador recusou a inutilização; a mensagem carrega o `cStat`."""

    def __init__(self, cstat: str, motivo: str | None) -> None:
        super().__init__(f"inutilização recusada: {cstat} {motivo or ''}".strip())
        self.cstat = cstat
        self.motivo = motivo


class RetornoDeOutraFaixa(ErroValidacaoNFe):
    """O `retInutNFe` não descreve a faixa pedida (outro modelo, série, ano, CNPJ, números ou ambiente).

    Resposta trocada ou atrasada: gravá-la seria registrar como inutilizada uma faixa que o autorizador não
    confirmou. Nada é gravado e o pedido pode ser repetido (o autorizador responde 256 se já tiver feito).
    É `ErroValidacaoNFe` de resposta, não de pedido: o `/v2` já trata assim (incerto, repetir é seguro).
    """


#: Campos do `infInut` do retorno que identificam a faixa (MOC 7.0 §5.3, `retInutNFe`), e o do pedido.
_CAMPOS_DA_FAIXA = (
    ("tpAmb", "tp_amb", False),
    ("cUF", "cuf", False),
    ("ano", "ano", False),
    ("CNPJ", "cnpj", False),
    ("mod", "modelo", False),
    ("serie", "serie", True),
    ("nNFIni", "numero_inicial", True),
    ("nNFFin", "numero_final", True),
)


def _conferir_faixa(elemento: etree._Element, pedido: Inutilizacao, *, aceita: bool) -> None:
    """Todo campo que o retorno traz tem de ser o do pedido, e no aceite (102) todos têm de vir.

    No XSD esses campos e o `nProt` são opcionais (`minOccurs=0`), mas 102 sem a faixa ou sem o protocolo não prova a
    inutilização. O 256 (já inutilizada) pode vir sem eles.
    O `infInut` existe: quem chama só chega aqui com cStat 102/256, e `interpretar_retorno` lê esse cStat
    de `retInutNFe/infInut/cStat` do mesmo `retInutNFe` (o próprio elemento, ou o primeiro descendente)
    que o caminho abaixo escolhe.
    """
    inf = elemento.xpath(
        "(descendant-or-self::nfe:retInutNFe)[1]/nfe:infInut", namespaces={"nfe": NS}
    )[0]
    if aceita and not (inf.findtext(f"{{{NS}}}nProt") or "").strip():
        raise RetornoDeOutraFaixa("cStat 102 sem nProt: não há protocolo que prove a inutilização")
    for campo, atributo, numerico in _CAMPOS_DA_FAIXA:
        valor = inf.findtext(f"{{{NS}}}{campo}")
        if valor is None:
            if aceita:
                raise RetornoDeOutraFaixa(
                    f"cStat 102 sem {campo}: não identifica a inutilização pedida"
                )
            continue
        valor = valor.strip()
        esperado = getattr(pedido, atributo)
        if numerico and not (valor.isascii() and valor.isdigit()):
            # Vazio ou não numérico: a resposta não se lê como faixa; depois da transmissão não é 500.
            raise RetornoDeOutraFaixa(f"retorno com {campo} ilegível: {valor!r}")
        igual = int(valor) == int(esperado) if numerico else valor == esperado
        if not igual:
            raise RetornoDeOutraFaixa(
                f"retorno de outra faixa: {campo} {valor} no lugar de {esperado}"
            )


def _chave_da_faixa(
    *,
    cnpj: str,
    modelo: str,
    serie: str,
    ano: str,
    numero_inicial: str,
    numero_final: str,
) -> dict[str, str]:
    return {
        "cnpj": cnpj,
        "modelo": modelo,
        "serie": str(int(serie)),
        "ano": ano,
        "numero_inicial": str(int(numero_inicial)),
        "numero_final": str(int(numero_final)),
    }


async def inutilizar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    cnpj: str,
    cuf: str,
    ano: str | int,
    modelo: str,
    serie: str | int,
    numero_inicial: str | int,
    numero_final: str | int,
    justificativa: str,
    url: str,
    certificado,
    transporte: TransporteSOAP,
    tp_amb: str,
) -> ResultadoInutilizacaoRegistrada:
    """Valida, assina, transmite e persiste a inutilização."""
    pedido: Inutilizacao = montar_inutilizacao(
        cuf=cuf,
        ano=ano,
        cnpj=cnpj,
        modelo=modelo,
        serie=serie,
        numero_inicial=numero_inicial,
        numero_final=numero_final,
        justificativa=justificativa,
        tp_amb=tp_amb,
    )

    faixa = _chave_da_faixa(
        cnpj=pedido.cnpj,
        modelo=pedido.modelo,
        serie=pedido.serie,
        ano=pedido.ano,
        numero_inicial=pedido.numero_inicial,
        numero_final=pedido.numero_final,
    )
    chave_trava = (
        f"inutilizacao:{pedido.cnpj}:{pedido.modelo}:{pedido.serie}:"
        f"{pedido.ano}:{pedido.numero_inicial}:{pedido.numero_final}"
    )
    await travar(sessao, tenant_id, chave_trava)
    existente = (
        await sessao.execute(
            select(NfeInutilizacao).where(
                NfeInutilizacao.tenant_id == tenant_id,
                *(getattr(NfeInutilizacao, campo) == valor for campo, valor in faixa.items()),
            )
        )
    ).scalar_one_or_none()
    if existente is not None:
        raise FaixaJaInutilizada(existente)

    assinado = assinar_inutilizacao(montar_inut_nfe(pedido), certificado)
    validar_inut_nfe(assinado)

    cliente = ClienteSefaz(transporte)
    resposta: RespostaSefaz = await cliente.chamar(
        url=url,
        xml_fiscal=assinado,
        servico=servicos_soap.NFE_INUTILIZACAO,
    )
    resultado = interpretar_retorno(resposta.elemento)
    if resultado.cstat in {CSTAT_HOMOLOGADA, CSTAT_JA_INUTILIZADO}:
        _conferir_faixa(resposta.elemento, pedido, aceita=resultado.cstat == CSTAT_HOMOLOGADA)

    registro = NfeInutilizacao(
        tenant_id=tenant_id,
        cuf=pedido.cuf,
        ano=pedido.ano,
        cnpj=pedido.cnpj,
        modelo=pedido.modelo,
        serie=pedido.serie,
        numero_inicial=pedido.numero_inicial,
        numero_final=pedido.numero_final,
        justificativa=pedido.justificativa,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=resultado.protocolo,
        xml_pedido=assinado.decode("utf-8"),
        proc_inutilizacao=(
            resultado.xml_retorno.decode("utf-8") if resultado.xml_retorno else None
        ),
    )
    sessao.add(registro)

    if resultado.cstat not in {CSTAT_HOMOLOGADA, CSTAT_JA_INUTILIZADO}:
        await sessao.rollback()
        raise InutilizacaoRecusada(resultado.cstat, resultado.motivo)

    await sessao.commit()
    return ResultadoInutilizacaoRegistrada(
        cuf=registro.cuf,
        ano=registro.ano,
        serie=registro.serie,
        numero_inicial=registro.numero_inicial,
        numero_final=registro.numero_final,
        cstat=registro.cstat,
        motivo=registro.motivo,
        protocolo=registro.protocolo,
    )


__all__ = [
    "CSTAT_JA_INUTILIZADO",
    "FaixaJaInutilizada",
    "InutilizacaoRecusada",
    "ResultadoInutilizacaoRegistrada",
    "RetornoDeOutraFaixa",
    "inutilizar",
]
