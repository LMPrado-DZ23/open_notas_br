"""O que o papel de treino da NFS-e precisa e a DPS não leva: o nome e o endereço de quem emite.

Vale o que vem no pedido (`emitente` ou, no corpo obsoleto, `emitente_do_papel`); o nome que faltar sai do cadastro do
estabelecimento (só leitura). O cadastro não guarda endereço. Faltando, o pedido é recusado: nada é inventado no papel.
"""

import uuid

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2.nfse import NfseNacionalV2In
from app.contrato_v2.nfse import EmitenteNfseIn, EnderecoNfseIn
from app.contrato_v2.tipos import Estrito
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.danfse.localidades import municipio
from app.db.models.consumidor import Empresa, Estabelecimento
from app.nfse.nota_simulada import EmitenteImpresso
from notasbr.cadastros import raiz_cnpj


class EmitenteDoPapelIn(Estrito):
    """Só da prévia: quem emite, para o corpo obsoleto, que não tem `emitente`. Os nomes são os da DPS."""

    xNome: str | None = Field(default=None, min_length=1, max_length=300)
    end: EnderecoNfseIn | None = None
    fone: str | None = Field(default=None, pattern=r"^[0-9]{6,20}$")
    email: str | None = Field(default=None, min_length=1, max_length=80)


class NfseNacionalPreviaV2In(NfseNacionalV2In):
    """O corpo obsoleto da emissão, mais `emitente_do_papel`, que a emissão não tem."""

    emitente_do_papel: EmitenteDoPapelIn | None = None


async def _nome_cadastrado(db: AsyncSession, tenant_id: uuid.UUID, cnpj: str) -> str | None:
    """O nome do estabelecimento deste CNPJ ou, sem ele, o da empresa da mesma raiz; sempre da própria conta."""
    do_estabelecimento = await db.scalar(
        select(Estabelecimento.nome).where(
            Estabelecimento.tenant_id == tenant_id, Estabelecimento.cnpj == cnpj
        )
    )
    return do_estabelecimento or await db.scalar(
        select(Empresa.nome).where(
            Empresa.tenant_id == tenant_id, Empresa.cnpj_raiz == raiz_cnpj(cnpj)
        )
    )


def em_branco(texto: str | None) -> bool:
    """Nada do texto aparece no papel: vazio, espaços ou caracteres invisíveis (o hífen discricionário U+00AD)."""
    return not any(c.isprintable() and not c.isspace() for c in texto or "")


async def emitente_impresso(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    informado: EmitenteNfseIn | EmitenteDoPapelIn | None,
    *,
    cnpj: str,
    grupo: str,
) -> EmitenteImpresso:
    """`grupo` é o nome do objeto no corpo, para a recusa dizer onde informar. Só espaços ou invisíveis é o mesmo que nada."""
    nome = (informado.xNome or "") if informado else ""
    if em_branco(nome) and cnpj:
        nome = await _nome_cadastrado(db, tenant_id, cnpj) or ""
    nome = "" if em_branco(nome) else nome.strip()
    endereco = informado.end if informado else None
    nacional = endereco.endNac if endereco else None
    local = municipio(nacional.cMun) if nacional else None
    faltas: dict[str, str] = {}
    if not nome:
        faltas[f"{grupo}.xNome"] = (
            f"informe em `{grupo}.xNome` ou dê nome ao estabelecimento deste CNPJ no cadastro "
            "(POST /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos)"
        )
    if nacional is None:
        faltas[f"{grupo}.end"] = (
            f"informe `{grupo}.end` com `xLgr`, `nro`, `xBairro` e `endNac` (`cMun` e `CEP`): o cadastro não guarda "
            "endereço"
        )
    else:
        assert endereco
        for campo in ("xLgr", "nro", "xBairro"):
            if em_branco(getattr(endereco, campo)):
                faltas[f"{grupo}.end.{campo}"] = f"informe `{grupo}.end.{campo}`"
        if local is None:
            faltas[f"{grupo}.end.endNac.cMun"] = (
                f"`{grupo}.end.endNac.cMun` não é um município do IBGE"
            )
    if faltas:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"o papel precisa do nome e do endereço de quem emite: {'; '.join(faltas.values())}",
            campo=next(iter(faltas)),
        )
    assert nome and informado and endereco and nacional and local
    return EmitenteImpresso(
        nome=nome,
        logradouro=endereco.xLgr,
        numero=endereco.nro,
        complemento=endereco.xCpl,
        bairro=endereco.xBairro,
        codigo_municipio=nacional.cMun,
        uf=local[1],
        cep=nacional.CEP,
        fone=informado.fone,
        email=informado.email,
    )


__all__ = ["EmitenteDoPapelIn", "NfseNacionalPreviaV2In", "emitente_impresso"]
