"""Quem emite a NF-e/NFC-e: CNPJ (pessoa jurídica) ou CPF (pessoa física, produtor rural), sem confundir os dois.

Fontes: NT 2018.001 v1.10 (emitente CPF na NF-e) e NT 2023.002 v1.00 da NFC-e ("Emitente Pessoa Física (CPF) com
Inscrição Estadual - NFC-e").

- **Tipo nunca sai só dos dígitos.** Na chave, o CPF vai precedido de zeros até 14 posições (NT 2018.001, 2.1), e um
  CNPJ que comece por `000` tem as mesmas 14 posições. O que separa é a série (G04e/J02e: 0-909 é CNPJ, 910-969 é
  CPF) e, no XML, a tag (`emit/CNPJ` ou `emit/CPF`). `da_chave` e `do_xml` devolvem o tipo junto.
- **Certificado:** e-CNPJ confere pelo CNPJ (regra 213 do MOC, CNPJ-base); e-CPF confere pelo CPF inteiro (regra F03A,
  rejeição 227). Um e-CNPJ nunca assina por um CPF, e o contrário também não.
- **Privacidade:** nenhuma mensagem daqui leva o número do CPF; dizem o campo e o motivo.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Final, Literal

from lxml import etree
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.numeracao import NumeracaoNFe
from app.db.models.produtor_rural import ProdutorRural
from notasbr.cadastros import (
    MENSAGEM_CNPJ_INVALIDO,
    cpf_valido,
    forma_cnpj,
    forma_cnpj_ou_cpf,
    mesma_raiz,
    normalizar_cnpj,
    raiz_cnpj,
)
from notasbr.chave import cnpj_da_chave

NS: Final = "http://www.portalfiscal.inf.br/nfe"
#: Faixa de série que identifica o emitente CPF na chave (NT 2018.001 v1.10, G04e, J02e e BA02-30).
SERIES_CHAVE_CPF: Final = range(910, 970)
FONTE_CERTIFICADO_CPF: Final = "NT 2018.001 v1.10, 4.2.3 (regra F03A, rejeição 227)"


@dataclass(frozen=True)
class Identidade:
    tipo: Literal["CNPJ", "CPF"]
    documento: str

    def __repr__(self) -> str:
        """Sem o documento: o objeto pode cair num log de exceção."""
        return f"Identidade(tipo={self.tipo!r})"


def tag_do_documento(documento: str, erro: type[Exception], papel: str) -> str:
    """`CNPJ` (14 posições, letras aceitas) ou `CPF` (11, DV conferido) para a tag do autor ou interessado; recusa o resto com `erro`.

    Os leiautes de evento (`leiauteEvento_v1.00.xsd`, P10/P11), de manifestação (`leiauteConfRecebto_v1.00.xsd`) e de
    distribuição (`distDFeInt_v1.01.xsd`, A05/A06) são escolha entre CNPJ e CPF. A mensagem não leva o valor: CPF com pontuação também tem 14
    posições.
    """
    if len(documento) == 11:
        if not (forma_cnpj_ou_cpf(documento) and cpf_valido(documento)):
            raise erro(f"CPF do {papel} inválido (dígito verificador ou formato)")
        return "CPF"
    if not forma_cnpj(documento):
        raise erro(
            f"CNPJ do {papel} inválido: {MENSAGEM_CNPJ_INVALIDO} (recebido com {len(documento)} posições)"
        )
    return "CNPJ"


def mascarar(documento: str) -> str:
    """CPF só com os 6 dígitos do meio (`***.444.777-**`); CNPJ como veio. Para resposta, webhook e log."""
    return f"***.{documento[3:6]}.{documento[6:9]}-**" if len(documento) == 11 else documento


def da_chave(chave: str) -> Identidade:
    """Emitente pela chave: série 910-969 é CPF (posições 10 a 20), as demais são CNPJ (7 a 20)."""
    serie = int(chave[22:25])
    if serie in SERIES_CHAVE_CPF:
        return Identidade("CPF", chave[9:20])
    return Identidade("CNPJ", cnpj_da_chave(chave))


def do_xml(raiz: etree._Element) -> Identidade | None:
    """Emitente pelo XML assinado (`emit/CNPJ` ou `emit/CPF`); `None` sem nenhum dos dois."""
    cnpj = raiz.findtext(f".//{{{NS}}}emit/{{{NS}}}CNPJ")
    if cnpj:
        return Identidade("CNPJ", cnpj.strip())
    cpf = raiz.findtext(f".//{{{NS}}}emit/{{{NS}}}CPF")
    return Identidade("CPF", cpf.strip()) if cpf else None


def do_certificado(certificado: object) -> Identidade | None:
    """Titular do certificado aberto (`CertificadoA1.cpf` no e-CPF, `.cnpj` no e-CNPJ)."""
    cpf = getattr(certificado, "cpf", None)
    if cpf:
        return Identidade("CPF", cpf)
    cnpj = normalizar_cnpj(getattr(certificado, "cnpj", None))
    return Identidade("CNPJ", cnpj) if cnpj else None


def exigir_certificado_do_emitente(certificado: object, emitente: Identidade) -> None:
    """Recusa assinar pelo emitente com certificado de outro titular (213 para CNPJ-base, 227 para CPF)."""
    titular = do_certificado(certificado)
    if emitente.tipo == "CPF":
        if titular != emitente:
            raise ErroDeCliente(
                CodigoErro.CERTIFICADO_CPF_DIVERGENTE,
                detalhe=(
                    "o certificado ativo não é o e-CPF do emitente (emitente.cpf): "
                    + (
                        "o titular é pessoa jurídica"
                        if titular and titular.tipo == "CNPJ"
                        else "outro CPF ou sem CPF"
                    )
                    + f" ({FONTE_CERTIFICADO_CPF})"
                ),
            )
        return
    do_titular = titular.documento if titular is not None and titular.tipo == "CNPJ" else None
    if not mesma_raiz(do_titular, emitente.documento):
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                "o certificado é de pessoa física e o emitente é CNPJ"
                if titular is not None and titular.tipo == "CPF"
                else f"CNPJ-base do certificado {raiz_cnpj(do_titular) or 'ausente'} ≠ CNPJ-base do emitente "
                f"{raiz_cnpj(emitente.documento)}"
            ),
        )


FONTE_EPEC_CPF: Final = (
    "NT 2018.001 v1.10, 13.1 (o EPEC não é disponibilizado ao emitente pessoa física) e P12-32 (EPEC só na série 0-889, "
    "rejeição 266)"
)
FONTE_SVC_CPF: Final = (
    "NT 2018.001 v1.10, 2.4.4: o uso da SVC e do EPEC pelo emitente pessoa física depende das mudanças no CCC, e "
    "nenhuma fonte do repositório diz que elas valem"
)


#: tpEmis aceitos para o emitente CPF, por modelo: 1 (normal) nos dois; 9 (off-line) só na NFC-e (MOC 7.0, Anexo IV,
#: §2: a off-line é da NFC-e). O esquema do pedido da NF-e já não tem o 9; a regra de domínio diz o mesmo.
TPEMIS_DO_CPF: Final = {55: frozenset({"1"}), 65: frozenset({"1", "9"})}
FONTE_TPEMIS_CPF: Final = (
    "NT 2018.001 v1.10 e NT 2023.002 v1.00 da NFC-e: só a emissão normal (e a off-line da NFC-e) foi tratada para o "
    "emitente pessoa física; FS-IA, SCAN e FS-DA (2, 3 e 5) não"
)


#: Modelos que contam na série do produtor rural: NF-e e NFC-e (o contador é por tenant, série e modelo).
MODELOS_DO_PRODUTOR: Final = (55, 65)


async def travar_serie_do_produtor(db: AsyncSession, tenant_id: uuid.UUID, serie: int) -> None:
    """A trava da numeração: a linha do contador de cada modelo da série, até o fim da transação.

    É a mesma linha que `app.nfe.numeracao.reservar` atualiza (e `app.contrato_v2.numeracao.preparar` trava): quem
    reserva número espera a troca do dono da série terminar, e a troca espera a reserva em andamento. Sem linha, ela
    nasce com `proximo_numero = 1`, que é o que a ausência já significa. Ordem fixa (55, depois 65): sem deadlock.
    """
    for modelo in MODELOS_DO_PRODUTOR:
        await db.execute(
            insert(NumeracaoNFe)
            .values(tenant_id=tenant_id, serie=serie, modelo=modelo, proximo_numero=1)
            .on_conflict_do_update(
                index_elements=[NumeracaoNFe.tenant_id, NumeracaoNFe.serie, NumeracaoNFe.modelo],
                set_={"proximo_numero": NumeracaoNFe.__table__.c.proximo_numero},
            )
        )


async def serie_usada(db: AsyncSession, tenant_id: uuid.UUID, serie: int) -> bool:
    """A série já teve número reservado (contador avançado, com ou sem documento) ou documento, em qualquer
    ambiente e modelo. Chamar depois de `travar_serie_do_produtor`, na mesma transação."""
    avancado = await db.scalar(
        select(NumeracaoNFe.id)
        .where(
            NumeracaoNFe.tenant_id == tenant_id,
            NumeracaoNFe.serie == serie,
            NumeracaoNFe.proximo_numero > 1,
        )
        .limit(1)
    )
    if avancado is not None:
        return True
    documento = await db.scalar(
        select(FiscalDocument.id)
        .where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.tipo_documento.in_((TipoDocumento.NFE, TipoDocumento.NFCE)),
            FiscalDocument.serie == str(serie),
        )
        .limit(1)
    )
    return documento is not None


def exigir_tpemis_do_cpf(cpf: str | None, *, tipo_emissao: str, modelo: int) -> None:
    """O emitente CPF só emite em tpEmis normal (ou off-line da NFC-e). Sem banco: a rota recusa antes de resolver a
    contingência (EPEC, SVC), que nem existe para ele."""
    if cpf is None:
        return
    if tipo_emissao not in TPEMIS_DO_CPF.get(modelo, frozenset()):
        # Lista do que é aceito, não do que é proibido: tpEmis novo ou fora do esquema não passa por omissão.
        fonte = {"4": FONTE_EPEC_CPF, "6": FONTE_SVC_CPF, "7": FONTE_SVC_CPF}.get(
            tipo_emissao, FONTE_TPEMIS_CPF
        )
        raise ErroDeCliente(
            CodigoErro.EMITENTE_CPF_NAO_SUPORTADO,
            detalhe=f"tpEmis {tipo_emissao} para emitente pessoa física",
            fonte=fonte,
        )


async def exigir_emitente_pf(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    cpf: str | None,
    uf: str,
    ie: str,
    serie: int,
    tipo_emissao: str,
    modelo: int,
) -> None:
    """Antes de numerar: o emitente CPF só emite em tpEmis normal (ou off-line da NFC-e) e na série que o tenant
    amarrou àquele CPF, UF e IE (`/v1/me/produtores-rurais`). Emitente CNPJ passa direto."""
    if cpf is None:
        return
    exigir_tpemis_do_cpf(cpf, tipo_emissao=tipo_emissao, modelo=modelo)
    # Até a reserva do número (na mesma transação), o dono da série não muda: `PUT/DELETE` da série esperam aqui.
    await travar_serie_do_produtor(db, tenant_id, serie)
    registro = await db.scalar(
        select(ProdutorRural).where(
            ProdutorRural.tenant_id == tenant_id, ProdutorRural.serie == serie
        )
    )
    if registro is None or (registro.cpf, registro.uf, registro.ie) != (cpf, uf.upper(), ie):
        raise ErroDeCliente(
            CodigoErro.EMITENTE_CPF_NAO_CADASTRADO,
            detalhe=(
                f"série {serie} sem cadastro de emitente pessoa física"
                if registro is None
                else f"série {serie} cadastrada para outro emitente.cpf, UF ou IE"
            ),
        )


async def exigir_cpf_cadastrado(db: AsyncSession, tenant_id: uuid.UUID, cpf: str) -> None:
    """Para consultar, manifestar ou registrar evento como pessoa física, o tenant tem de ter cadastrado o CPF em
    `/v1/me/produtores-rurais` (em qualquer série)."""
    cadastrado = await db.scalar(
        select(ProdutorRural.id)
        .where(ProdutorRural.tenant_id == tenant_id, ProdutorRural.cpf == cpf)
        .limit(1)
    )
    if cadastrado is None:
        raise ErroDeCliente(
            CodigoErro.EMITENTE_CPF_NAO_CADASTRADO,
            detalhe="o CPF do e-CPF ativo não está cadastrado no tenant (/v1/me/produtores-rurais)",
        )


def exigir_certificado_do_cpf(certificado: object, cpf: str | None) -> None:
    """Só para o emitente CPF: o e-CPF ativo tem de ser do mesmo CPF (F03A, 227). O CNPJ segue a regra de cada rota."""
    if cpf is not None:
        exigir_certificado_do_emitente(certificado, Identidade("CPF", cpf))


FONTE_INUTILIZACAO_CPF: Final = (
    "NT 2018.001 v1.10, 6.1 (o controle de inutilização não se aplica ao emitente pessoa física; o leiaute do pedido "
    "não prevê CPF) e I02a (série 910-969 recusada, rejeição 266)"
)


def recusar_inutilizacao_de_cpf(certificado: object, serie: int) -> None:
    """A inutilização não existe para o emitente pessoa física: nem série de CPF, nem assinatura por e-CPF."""
    if serie in SERIES_CHAVE_CPF or getattr(certificado, "cpf", None):
        raise ErroDeCliente(
            CodigoErro.EMITENTE_CPF_NAO_SUPORTADO,
            detalhe="inutilização de numeração para emitente pessoa física",
            fonte=FONTE_INUTILIZACAO_CPF,
        )


__all__ = [
    "FONTE_CERTIFICADO_CPF",
    "FONTE_EPEC_CPF",
    "FONTE_INUTILIZACAO_CPF",
    "FONTE_SVC_CPF",
    "SERIES_CHAVE_CPF",
    "Identidade",
    "da_chave",
    "do_certificado",
    "do_xml",
    "exigir_certificado_do_cpf",
    "exigir_certificado_do_emitente",
    "exigir_cpf_cadastrado",
    "exigir_emitente_pf",
    "exigir_tpemis_do_cpf",
    "mascarar",
    "recusar_inutilizacao_de_cpf",
    "serie_usada",
    "tag_do_documento",
    "travar_serie_do_produtor",
]
