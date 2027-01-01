"""Por onde a NFS-e de um município é emitida (ONB-133), e com base em quê.

Responde uma de quatro situações, para `GET /v2/capacidades`, para o preflight e para as recusas da emissão:

- `nacional`: Emissor Nacional;
- `municipal_com_driver`: webservice do município, com registro utilizável em `municipios_nfse`;
- `municipal_sem_driver`: o município não usa o Emissor Nacional e o motor não tem por onde emitir;
- `indefinida`: a fonte não diz.

A base é, nesta ordem: a decisão da emissão (`rota_da_configuracao`), quando a configuração fiscal do tenant a torna
certa (obrigação do Simples, MEI ou parâmetro confirmado); senão, a planilha de adesão versionada
(`app.cadastro.municipios`), a partir do início de vigência que ela traz. Nada é inferido: município sem par na
planilha, ou data anterior à vigência, fica `indefinida`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from typing import Final, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.cadastro import municipios
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import hoje_em_brasilia
from app.danfse import localidades
from app.db.models.enums import AmbienteFiscal
from app.db.models.municipio import MunicipioNFSe
from app.db.models.tenant import TenantFiscalConfig
from app.nfse import competencia, emissao_municipal
from app.nfse import regime as regimes
from app.nfse.abrasf204.roteamento import (
    CodigoRotaMunicipal,
    ErroRotaMunicipal,
    conferir_mecanismo_de_credencial,
    configuracao_do_registro,
)
from app.nfse.servico import rota_da_configuracao

Emissao = Literal["nacional", "municipal_com_driver", "municipal_sem_driver", "indefinida"]
DATA_ADESAO: Final = date(2026, 11, 24)
FONTE_ADESAO: Final = (
    f"data/municipios-nfse.json (planilha gov.br de municípios aderentes, {DATA_ADESAO:%d/%m/%Y})"
)
#: Nome do contrato v2 (ONB-080) para os códigos da rota municipal que ele define; os outros seguem com o seu.
_NO_CONTRATO: Final = {
    CodigoRotaMunicipal.MUNICIPIO_SEM_REGISTRO: CodigoErro.MUNICIPIO_SEM_DRIVER,
    CodigoRotaMunicipal.PROVEDOR_SEM_DRIVER: CodigoErro.MUNICIPIO_SEM_DRIVER,
    CodigoRotaMunicipal.CREDENCIAL_AUSENTE: CodigoErro.CREDENCIAL_MUNICIPAL_AUSENTE,
}


def codigo_do_contrato(codigo: CodigoRotaMunicipal) -> CodigoErro:
    return _NO_CONTRATO.get(codigo) or CodigoErro(codigo.value)


def recusa_do_contrato(exc: ErroRotaMunicipal) -> ErroDeCliente:
    """A recusa da rota municipal como o v2 a devolve: código do contrato, motivo e pendência."""
    return ErroDeCliente(
        codigo_do_contrato(exc.codigo), detalhe=exc.motivo, pendencia=exc.pendencia
    )


@dataclass(frozen=True, slots=True)
class Atendimento:
    codigo_ibge: str
    nome: str
    uf: str
    emissao: Emissao
    base: str
    fonte: str | None
    #: O que falta para emitir ou para saber. `None` só quando nada falta.
    pendencia: str | None = None
    #: Código com que a emissão recusa hoje, pela mesma causa.
    codigo: CodigoErro | None = None


def _nao_aderente(config: TenantFiscalConfig) -> bool:
    """A planilha de adesão diz que o município está fora do Emissor Nacional.

    Só decide quando a configuração não tem o parâmetro confirmado: fora de produção, `decidir_rota` o deixa seguir
    pelo nacional, e a SEFIN recusaria com E0312.
    """
    adesao = municipios.por_ibge(config.municipio_ibge)
    inicio = _inicio_da_vigencia(adesao) if adesao is not None else None
    return (
        adesao is not None
        and not adesao.atende_padrao_nacional
        and inicio is not None
        and hoje_em_brasilia() >= inicio
    )


def _inicio_da_vigencia(adesao: municipios.Municipio) -> date | None:
    """O início de vigência da planilha; `None` quando ela não traz a data (vazia ou fora de `DD/MM/AAAA`)."""
    try:
        return datetime.strptime(adesao.inicio_vigencia, "%d/%m/%Y").date()
    except ValueError:
        return None


def exigir_rota(
    config: TenantFiscalConfig, mes: str, regime: regimes.Regime, *, municipal: bool
) -> None:
    """O modelo do contrato v2 (`nfse-municipal` ou `nfse-nacional`) é o da rota desta configuração?

    Regra única da emissão e do preflight; recusa antes do certificado, do número e da rede. `mes` é a competência, e
    `regime`, o do prestador nela (`regime_na_competencia`, ou o `opSimpNac` do pedido), que a E0039 pede.
    """
    decisao = rota_da_configuracao(config, mes, regime)
    codigo = config.municipio_ibge
    if municipal:
        if decisao.rota == "municipal":
            return
        if decisao.confirmado:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=(
                    f"a NFS-e do município {codigo} sai pelo Emissor Nacional: use POST "
                    f"/v2/nfse-nacional/documentos ({decisao.motivo})"
                ),
            )
    elif decisao.rota == "municipal" or (not decisao.confirmado and _nao_aderente(config)):
        raise ErroDeCliente(
            CodigoErro.MUNICIPIO_NAO_ADERENTE,
            detalhe=(
                f"o município {codigo} não usa o Emissor Nacional "
                f"({decisao.motivo if decisao.confirmado else FONTE_ADESAO}): use POST /v2/nfse-municipal/documentos"
            ),
        )
    elif decisao.permitido:
        return
    raise ErroDeCliente(
        CodigoErro.NFSE_ROTA_INDEFINIDA, detalhe=decisao.motivo, pendencia=decisao.pendencia
    )


async def registro_utilizavel(
    sessao: AsyncSession, codigo: str, ambiente: AmbienteFiscal
) -> MunicipioNFSe:
    """O registro do município que a emissão aceita neste ambiente, ou a mesma recusa dela (`ErroRotaMunicipal`)."""
    registro = await sessao.get(MunicipioNFSe, codigo, populate_existing=True)
    return conferir_registro(codigo, registro, ambiente)


def conferir_registro(
    codigo: str, registro: MunicipioNFSe | None, ambiente: AmbienteFiscal
) -> MunicipioNFSe:
    """A conferência de `registro_utilizavel` sobre uma linha já lida."""
    if registro is None:
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.MUNICIPIO_SEM_REGISTRO,
            f"município {codigo} sem registro de driver municipal em municipios_nfse",
            pendencia="CONTRATO_MUNICIPAL: manual, XSD e URL por ambiente da prefeitura, com fonte oficial",
        )
    configuracao_do_registro(registro, ambiente=emissao_municipal._ambiente(ambiente.value))
    conferir_mecanismo_de_credencial(
        registro, credencial_suportada=emissao_municipal.CREDENCIAL_SUPORTADA
    )
    return registro


def _municipal(
    codigo: str, registro: MunicipioNFSe | None, ambiente: AmbienteFiscal
) -> tuple[Emissao, str, str | None, str | None, CodigoErro | None]:
    """`(emissao, base, fonte, pendencia, codigo)` pelo registro do município."""
    try:
        registro = conferir_registro(codigo, registro, ambiente)
    except ErroRotaMunicipal as exc:
        return (
            "municipal_sem_driver",
            exc.motivo,
            None,
            exc.pendencia,
            codigo_do_contrato(exc.codigo),
        )
    return (
        "municipal_com_driver",
        "registro do município em municipios_nfse, driver ABRASF 2.04",
        registro.fonte_url,
        None,
        None,
    )


def _montar(
    codigo_ibge: str,
    emissao: Emissao,
    base: str,
    fonte: str | None = None,
    pendencia: str | None = None,
    codigo: CodigoErro | None = None,
) -> Atendimento | None:
    localidade = localidades.municipio(codigo_ibge)
    if localidade is None:
        return None
    nome, uf = localidade
    return Atendimento(codigo_ibge, nome, uf, emissao, base, fonte, pendencia, codigo)


def pela_adesao(
    codigo_ibge: str,
    registro: MunicipioNFSe | None,
    *,
    ambiente: AmbienteFiscal,
    quando: date,
) -> Atendimento | None:
    """A situação da cidade sem a configuração de nenhuma empresa, pela planilha de adesão e pelo `registro` dela.

    `None` quando o código não existe na tabela do IBGE.
    """
    if localidades.municipio(codigo_ibge) is None:
        return None
    saida = partial(_montar, codigo_ibge)

    # Sem par confirmado, só a produção recusa a emissão por isso; fora dela o nacional segue (`decidir_rota`).
    indefinida = CodigoErro.NFSE_ROTA_INDEFINIDA if ambiente is AmbienteFiscal.PRODUCAO else None
    adesao = municipios.por_ibge(codigo_ibge)
    if adesao is None:
        return saida(
            "indefinida",
            "a grafia do município na planilha de adesão não casa com a do IBGE",
            FONTE_ADESAO,
            "ADESAO_MUNICIPAL: confirme no portal da NFS-e se o município usa o Emissor Nacional",
            indefinida,
        )
    inicio = _inicio_da_vigencia(adesao)
    if inicio is None:
        return saida(
            "indefinida",
            "a planilha de adesão não traz o início de vigência do município",
            FONTE_ADESAO,
            "VIGENCIA_ADESAO: confirme no portal da NFS-e desde quando o município usa o Emissor Nacional",
            indefinida,
        )
    if quando < inicio:
        return saida(
            "indefinida",
            f"a planilha de adesão só descreve o município a partir de {inicio.isoformat()}",
            FONTE_ADESAO,
            f"ADESAO_MUNICIPAL: confirme no município por onde a NFS-e saía em {quando.isoformat()}",
            indefinida,
        )
    confirmar = (
        "PARAMETRO_MUNICIPAL: a configuração fiscal do tenant ainda não tem o `aderenteEmissorNacional` confirmado "
        "(`aderente_confirmado_em` e `aderente_fonte`)"
    )
    if adesao.atende_padrao_nacional:
        return saida(
            "nacional",
            "município aderente ao Emissor Nacional na planilha de adesão",
            FONTE_ADESAO,
            confirmar if ambiente is AmbienteFiscal.PRODUCAO else None,
            CodigoErro.NFSE_ROTA_INDEFINIDA if ambiente is AmbienteFiscal.PRODUCAO else None,
        )
    emissao, base, fonte, pendencia, codigo = _municipal(codigo_ibge, registro, ambiente)
    return saida(
        emissao,
        f"município sem Emissor Nacional na planilha de adesão ({adesao.status_convenio}); {base}",
        fonte or FONTE_ADESAO,
        pendencia or confirmar,
        codigo or CodigoErro.NFSE_ROTA_INDEFINIDA,
    )


async def atendimento(
    sessao: AsyncSession,
    *,
    codigo_ibge: str,
    ambiente: AmbienteFiscal,
    quando: date,
    config: TenantFiscalConfig | None,
) -> Atendimento | None:
    """`None` quando o código não existe na tabela do IBGE."""
    if localidades.municipio(codigo_ibge) is None:
        return None
    registro = await sessao.get(MunicipioNFSe, codigo_ibge, populate_existing=True)
    saida = partial(_montar, codigo_ibge)

    if config is not None:
        # O regime declarado para a data; sem declaração, o atual, como o preflight: é informação, não emissão, e a
        # emissão recusa a data sem regime conhecido (`regime_na_competencia`).
        regime = regimes.conhecido(config, quando, hoje_em_brasilia()) or regimes.atual(config)
        decisao = rota_da_configuracao(config, competencia.mes(quando), regime)
        if decisao.confirmado and decisao.rota == "nacional":
            return saida("nacional", decisao.motivo, config.aderente_fonte)
        if decisao.confirmado:
            emissao, base, fonte, pendencia, codigo = _municipal(codigo_ibge, registro, ambiente)
            return saida(
                emissao,
                f"{decisao.motivo}; {base}",
                fonte or config.aderente_fonte,
                pendencia,
                codigo,
            )

    return pela_adesao(codigo_ibge, registro, ambiente=ambiente, quando=quando)


__all__ = [
    "DATA_ADESAO",
    "FONTE_ADESAO",
    "Atendimento",
    "Emissao",
    "atendimento",
    "codigo_do_contrato",
    "conferir_registro",
    "exigir_rota",
    "pela_adesao",
    "recusa_do_contrato",
    "registro_utilizavel",
]
