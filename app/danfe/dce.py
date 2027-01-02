"""DACE — Declaração Auxiliar de Conteúdo eletrônica, gerada do XML (autorizado ou, sem prova, do assinado).

Fonte do leiaute: Manual DC-e, Anexo II v1.0 (`sources/oficiais/insumos-2026-12-03/dce/manuais/`), e a NT 2024.001 §9
(máscara do CPF). Este módulo lê o XML; `app.danfe.dace_desenho` desenha os dois modelos (§2.5.1 completa e §2.5.2
resumida). O **CPF sai mascarado** (`NNN.***.***-NN`, NT 2024.001 §9, LGPD); o `idOutros` sai como veio. Em
homologação, "EMITIDA EM HOMOLOGAÇÃO"; na contingência off-line sem protocolo, "EMITIDA EM CONTINGÊNCIA" (§2).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.danfe import formatos
from app.danfe.base import ErroRepresentacao
from app.danfe.comum import (
    TEXTO_DCE_CONTINGENCIA,
    avisos_sem_valor_fiscal,
    dce_em_contingencia,
    protocolo_com_data,
)
from app.danfe.formatos import como_veio, decimal_do_xml
from notasbr.cadastros import formatar_cnpj
from notasbr.xml_util import filhos, local, parse_seguro, primeiro, texto_em

#: Anexo I, X02.
MODALIDADES = {
    "0": "Transporte pelos correios",
    "1": "Transporte por conta própria",
    "2": "Transporte por empresa transportadora",
}
GRUPOS_EMISSOR = (
    ("Fisco", "FISCO", "xOrgao"),
    ("Marketplace", "MARKETPLACE", "xNome"),
    ("Transportadora", "TRANSPORTADORA", "xNome"),
    ("ECT", "CORREIOS (ECT)", "xNome"),
)


@dataclass(slots=True)
class ItemDace:
    numero: str
    descricao: str
    quantidade: str
    valor: str


@dataclass(slots=True)
class DadosDace:
    chave: str = ""
    numero: str = ""
    serie: str = ""
    emissao: str = ""
    ambiente: str = ""
    tipo_emissao: str = ""
    modalidade: str = ""
    protocolo: str = ""
    status: str = ""
    remetente_documento: str = ""
    remetente_nome: str = ""
    remetente_cidade: str = ""
    remetente_endereco: str = ""
    destinatario_documento: str = ""
    destinatario_nome: str = ""
    destinatario_cidade: str = ""
    destinatario_endereco: str = ""
    emissor_rotulo: str = ""
    emissor_cnpj: str = ""
    emissor_nome: str = ""
    itens: list[ItemDace] = field(default_factory=list)
    total: str = ""
    informacoes_complementares: str = ""
    informacoes_fisco: str = ""
    observacoes: list[str] = field(default_factory=list)
    qr_code: str = ""


def _valor(no, caminho: str) -> str:
    """Texto do caminho a partir de `no`; nó ou caminho ausente dá vazio, nunca um valor suposto."""
    return texto_em(no, caminho) or ""


def moeda(valor: str) -> str:
    """`R$` com vírgula nas casas decimais e ponto no milhar (modelo do Anexo II §2.5.1)."""
    return f"R$ {formatos.moeda(valor)}" if valor else ""


#: `nDC` tem até 9 dígitos no leiaute.
_NUMERO = re.compile(r"[0-9]{1,9}")


def quantidade(valor: str) -> str:
    """Quantidade sem zeros não significativos (`2.0000` sai `2`; `0.5000` sai `0,5`)."""
    numero = decimal_do_xml(valor)
    if numero is None:
        return como_veio(valor)
    return f"{numero.normalize():f}".replace(".", ",")


def mascarar_documento(no) -> str:
    """CNPJ com máscara; CPF com a máscara da LGPD (NT 2024.001 §9: `NNN.***.***-NN`); `idOutros` como veio."""
    cnpj, cpf = _valor(no, "CNPJ"), _valor(no, "CPF")
    if cnpj:
        return formatar_cnpj(cnpj)
    if len(cpf) == 11:
        return f"{cpf[:3]}.***.***-{cpf[9:]}"
    return _valor(no, "idOutros")


def numero_com_mascara(numero: str) -> str:
    """`Nº 999.999.999` do modelo (§2.5.1)."""
    return (
        f"{int(numero):011,d}".replace(",", ".") if _NUMERO.fullmatch(numero) else como_veio(numero)
    )


def _endereco(no) -> tuple[str, str]:
    partes = [_valor(no, tag) for tag in ("xLgr", "nro", "xCpl", "xBairro")]
    cidade = "-".join(filter(None, (_valor(no, "xMun"), _valor(no, "UF"))))
    endereco = ", ".join(filter(None, [*partes, cidade, formatos.cep(_valor(no, "CEP"))]))
    return cidade, endereco


def _data(valor: str) -> str:
    achado = re.match(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9:]{8})", valor)
    return f"{achado[3]}-{achado[2]}-{achado[1]} {achado[4]}" if achado else valor


def extrair_dace(xml: bytes) -> DadosDace:
    """Campos da DACE a partir do `dceProc` ou da `DCe` assinada."""
    raiz = parse_seguro(xml)
    dce = raiz if local(raiz.tag) == "DCe" else primeiro(raiz, "DCe")
    inf = primeiro(dce, "infDCe")
    if inf is None:
        raise ErroRepresentacao("o XML não é uma DC-e (sem DCe/infDCe)")
    protocolo = next((no for no in raiz.iter() if local(no.tag) == "infProt"), None)
    emit, dest = primeiro(inf, "emit"), primeiro(inf, "dest")
    remetente_cidade, remetente_endereco = _endereco(primeiro(emit, "enderEmit"))
    destinatario_cidade, destinatario_endereco = _endereco(primeiro(dest, "enderDest"))
    modalidade = _valor(inf, "transp/modTrans")
    dados = DadosDace(
        chave=(inf.get("Id") or "").removeprefix("DCe"),
        numero=_valor(inf, "ide/nDC"),
        serie=_valor(inf, "ide/serie"),
        emissao=_data(_valor(inf, "ide/dhEmi")),
        ambiente=_valor(inf, "ide/tpAmb"),
        tipo_emissao=_valor(inf, "ide/tpEmis"),
        modalidade=f"{modalidade}-{MODALIDADES.get(modalidade, '')}".rstrip("-"),
        protocolo=_valor(protocolo, "nProt"),
        status=_valor(protocolo, "cStat"),
        remetente_documento=mascarar_documento(emit),
        remetente_nome=_valor(emit, "xNome"),
        remetente_cidade=remetente_cidade,
        remetente_endereco=remetente_endereco,
        destinatario_documento=mascarar_documento(dest),
        destinatario_nome=_valor(dest, "xNome"),
        destinatario_cidade=destinatario_cidade,
        destinatario_endereco=destinatario_endereco,
        total=moeda(_valor(inf, "total/vDC")),
        informacoes_complementares=_valor(inf, "infAdic/infCpl"),
        informacoes_fisco=_valor(inf, "infAdic/infAdFisco"),
        observacoes=[_valor(inf, "infDec/xObs1"), _valor(inf, "infDec/xObs2")],
        qr_code=_valor(dce, "infDCeSupl/qrCodDCe"),
    )
    for tag, rotulo, nome in GRUPOS_EMISSOR:
        grupo = primeiro(inf, tag)
        if grupo is not None:
            dados.emissor_rotulo = rotulo
            dados.emissor_cnpj = mascarar_documento(grupo)
            dados.emissor_nome = _valor(grupo, nome)
    for det in filhos(inf, "det"):
        dados.itens.append(
            ItemDace(
                numero=det.get("nItem") or "",
                descricao=_valor(det, "prod/xProd"),
                quantidade=quantidade(_valor(det, "prod/qCom")),
                valor=moeda(_valor(det, "prod/vProd")),
            )
        )
    return dados


def avisos_da_dace(dados: DadosDace) -> list[str]:
    return avisos_sem_valor_fiscal(
        "dce",
        dados.ambiente,
        dados.protocolo,
        tipo_emissao=dados.tipo_emissao,
        status=dados.status,
    )


def texto_do_protocolo(dados: DadosDace) -> str:
    """Campo "PROTOCOLO DE AUTORIZAÇÃO": o número; na contingência sem protocolo, "EMITIDA EM CONTINGÊNCIA" (§2.5.1)."""
    if dados_em_contingencia(dados):
        return TEXTO_DCE_CONTINGENCIA
    return protocolo_com_data(dados.protocolo, "")


def dados_em_contingencia(dados: DadosDace) -> bool:
    return dce_em_contingencia("dce", dados.tipo_emissao, dados.protocolo)


def gerar_dace(dados: DadosDace, *, resumida: bool = False) -> bytes:
    from app.danfe.dace_desenho import desenhar

    return desenhar(dados, resumida=resumida)


__all__ = [
    "DadosDace",
    "ItemDace",
    "extrair_dace",
    "gerar_dace",
    "mascarar_documento",
    "moeda",
    "numero_com_mascara",
    "quantidade",
    "texto_do_protocolo",
]
