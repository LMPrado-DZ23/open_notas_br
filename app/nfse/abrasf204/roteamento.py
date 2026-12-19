"""Roteamento municipal: da `DecisaoRota` (app/nfse/roteamento.py) ao emissor que atende a nota.

Regra, em ordem:

1. A decisão nacional/municipal **continua sendo** a de `decidir_rota` (obrigação do Simples, parâmetro
   `aderenteEmissorNacional`). Município aderente ao Emissor Nacional fica no nacional **mesmo** que exista
   registro ABRASF para ele: o registro não reabre uma decisão que a norma já tomou.
2. Rota municipal consulta o registro `municipios_nfse`. Provedor `abrasf_2_04` com URL do ambiente e
   fonte registrada vira um `Emissor` com a configuração do driver; o `DriverAbrasf204` é montado depois
   (`Emissor.montar_driver`), quando o chamador já tem transporte e certificado. Assim a recusa por
   registro sai **antes** de abrir certificado ou consumir número de RPS.
3. Qualquer outra situação levanta `ErroRotaMunicipal` com **código estável** (`CodigoRotaMunicipal`),
   motivo e pendência — nunca cai para o nacional por omissão.

A decisão chega **amarrada** ao município e ao ambiente (`DecisaoMunicipal`, criada por
`decidir_rota_municipal`): `resolver_emissor` não recebe código IBGE nem ambiente avulsos, então uma
decisão calculada para o município A não monta o driver de B. `emissor_do_registro` é o mesmo caminho
sem a decisão, para quem fala com o município **onde a nota já foi emitida** (consulta e cancelamento):
ali a pergunta não é "por onde emitir", é "onde está a nota".

Registro: `namespace_xml`, quando preenchido, precisa ser o `targetNamespace` do XSD 2.04; `homologado`
falso só atende homologação — produção exige registro que já passou por emissão real.

Cada código de `CodigoRotaMunicipal` existe com o mesmo valor no catálogo HTTP
(`app/core/catalogo_erros.py`); o handler de `app/main.py` converte `ErroRotaMunicipal` em
`application/problem+json` com `codigo`, `proxima_acao` e a `pendencia` deste módulo.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates.cofre import CertificadoA1
from app.core.crypto import Cofre
from app.db.models.municipio import MunicipioNFSe
from app.nfse import credenciais
from app.nfse.abrasf204.driver import (
    ConfiguracaoAbrasf204,
    CredencialWs,
    DriverAbrasf204,
    TransporteSoapAbrasf,
)
from app.nfse.abrasf204.esquema import NS_NFSE, VERSAO_LEIAUTE
from app.nfse.roteamento import DecisaoRota, decidir_rota

Ambiente = Literal["homologacao", "producao"]

#: Valor de `municipios_nfse.provedor` atendido pelo driver genérico.
PROVEDOR_ABRASF_204 = "abrasf_2_04"


class CodigoRotaMunicipal(StrEnum):
    """Códigos estáveis. Renomear é quebra de contrato com quem trata o erro."""

    #: `decidir_rota` não permitiu a rota (parâmetro municipal não confirmado em produção).
    ROTA_INDEFINIDA = "NFSE_ROTA_INDEFINIDA"
    #: Rota municipal e nenhum registro do município em `municipios_nfse`.
    MUNICIPIO_SEM_REGISTRO = "NFSE_MUNICIPIO_SEM_REGISTRO"
    #: Município registrado com provedor que não tem driver municipal implementado.
    PROVEDOR_SEM_DRIVER = "NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER"
    #: Registro ABRASF 2.04 sem URL do ambiente, ou com URL recusada pela política de destino.
    REGISTRO_INCOMPLETO = "NFSE_REGISTRO_MUNICIPAL_INCOMPLETO"
    #: Registro com versão, encoding ou namespace diferente do que o driver 2.04 implementa.
    REGISTRO_INCOMPATIVEL = "NFSE_REGISTRO_MUNICIPAL_INCOMPATIVEL"
    #: Registro ainda não homologado pedido em produção.
    MUNICIPIO_NAO_HOMOLOGADO = "NFSE_MUNICIPIO_NAO_HOMOLOGADO"
    #: O município exige credencial de webservice e o tenant não tem uma ativa e completa.
    CREDENCIAL_AUSENTE = "NFSE_CREDENCIAL_MUNICIPAL_AUSENTE"
    #: O município exige credencial de webservice e o transporte não tem mecanismo para enviá-la: o padrão
    #: 2.04 não define campo nem cabeçalho para usuário/senha, e o registro não diz qual o município usa.
    CREDENCIAL_SEM_MECANISMO = "NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO"


class ErroRotaMunicipal(Exception):
    """A nota não tem emissor utilizável. `codigo` é o que se compara; a mensagem é para gente."""

    def __init__(self, codigo: CodigoRotaMunicipal, motivo: str, *, pendencia: str) -> None:
        super().__init__(f"[{codigo.value}] {motivo}")
        self.codigo = codigo
        self.motivo = motivo
        self.pendencia = pendencia


@dataclass(frozen=True, slots=True)
class DecisaoMunicipal:
    """`DecisaoRota` com o município e o ambiente para os quais ela foi calculada."""

    codigo_ibge: str
    ambiente: Ambiente
    decisao: DecisaoRota

    def __post_init__(self) -> None:
        if len(self.codigo_ibge) != 7 or not (
            self.codigo_ibge.isascii() and self.codigo_ibge.isdigit()
        ):
            raise ValueError(f"código IBGE inválido: {self.codigo_ibge!r}")
        if self.ambiente not in ("homologacao", "producao"):
            raise ValueError(f"ambiente inválido: {self.ambiente!r}")


def decidir_rota_municipal(
    *,
    codigo_ibge: str,
    ambiente: Ambiente,
    aderente_emissor_nacional: bool,
    aderente_confirmado: bool,
    simples_nacional: bool,
    optante_mei: bool,
    competencia: str | None,
) -> DecisaoMunicipal:
    """Calcula `decidir_rota` para o ambiente e devolve a decisão amarrada ao município."""
    return DecisaoMunicipal(
        codigo_ibge=codigo_ibge,
        ambiente=ambiente,
        decisao=decidir_rota(
            aderente_emissor_nacional=aderente_emissor_nacional,
            aderente_confirmado=aderente_confirmado,
            simples_nacional=simples_nacional,
            optante_mei=optante_mei,
            competencia=competencia,
            ambiente=ambiente,
        ),
    )


@dataclass(frozen=True, slots=True)
class Emissor:
    """Quem atende a nota. `configuracao` só existe na rota municipal."""

    rota: Literal["nacional", "abrasf_2_04"]
    motivo: str
    configuracao: ConfiguracaoAbrasf204 | None = None
    credencial: CredencialWs | None = None
    #: Inscrição municipal do tenant naquele município (não é segredo), para o `Prestador`.
    inscricao_municipal: str | None = None

    def montar_driver(
        self, *, transporte: TransporteSoapAbrasf, certificado: CertificadoA1 | None = None
    ) -> DriverAbrasf204:
        """O driver do município com o transporte e o certificado de quem chama."""
        if self.configuracao is None:
            raise ValueError("a rota nacional não tem driver municipal")
        return DriverAbrasf204(
            configuracao=self.configuracao,
            transporte=transporte,
            certificado=certificado,
            credencial=self.credencial,
        )


def _valor(campo: Any) -> Any:
    """Enum do ORM -> texto; texto continua texto."""
    return getattr(campo, "value", campo)


def configuracao_do_registro(
    municipio: MunicipioNFSe, *, ambiente: Ambiente, versao_soap: str = "1.1"
) -> ConfiguracaoAbrasf204:
    """Traduz a linha do registro em configuração do driver, recusando registro incompleto.

    `ambiente` não tem padrão: produção escolhida por omissão é emissão irreversível por acidente.
    """
    codigo = municipio.codigo_ibge
    if _valor(municipio.provedor) != PROVEDOR_ABRASF_204:
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.PROVEDOR_SEM_DRIVER,
            f"município {codigo} registrado com o provedor {_valor(municipio.provedor)!r}, "
            "sem driver municipal implementado (só o ABRASF 2.04 genérico existe)",
            pendencia="implementar o driver do provedor, com manual e XSD oficiais do provedor",
        )
    if municipio.versao_layout not in (None, VERSAO_LEIAUTE):
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.REGISTRO_INCOMPATIVEL,
            f"município {codigo} com provedor abrasf_2_04 e versao_layout {municipio.versao_layout!r}",
            pendencia="corrigir provedor ou versao_layout no registro conforme o manual do município",
        )
    if _valor(municipio.encoding) != "UTF-8":
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.REGISTRO_INCOMPATIVEL,
            f"município {codigo} registrado com encoding {_valor(municipio.encoding)!r}; "
            "o manual ABRASF 2.04 (item 7.4) fixa UTF-8",
            pendencia="conferir o encoding no manual do município e corrigir o registro",
        )
    if municipio.namespace_xml not in (None, NS_NFSE):
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.REGISTRO_INCOMPATIVEL,
            f"município {codigo} registrado com namespace {municipio.namespace_xml!r}; "
            f"o XSD ABRASF 2.04 usa {NS_NFSE!r}",
            pendencia="conferir o namespace no manual do município; outro namespace exige outro driver",
        )
    if ambiente == "producao" and not municipio.homologado:
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.MUNICIPIO_NAO_HOMOLOGADO,
            f"município {codigo} ainda não homologado; só atende o ambiente de homologação",
            pendencia="emitir em homologação de ponta a ponta e marcar `homologado` no registro",
        )
    url = municipio.url_homologacao if ambiente == "homologacao" else municipio.url_producao
    if not url:
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.REGISTRO_INCOMPLETO,
            f"município {codigo} sem URL de webservice para {ambiente} no registro",
            pendencia=f"registrar a URL de {ambiente} com a fonte oficial do município (fonte_url)",
        )
    try:
        return ConfiguracaoAbrasf204(
            codigo_ibge=codigo,
            url=url,
            versao_soap=versao_soap,
            assina_rps=bool(municipio.assina_rps),
            assina_lote=bool(municipio.assina_lote),
        )
    except ValueError as exc:
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.REGISTRO_INCOMPLETO,
            f"município {codigo}: {exc}",
            pendencia="corrigir o registro do município",
        ) from exc


def conferir_mecanismo_de_credencial(
    municipio: MunicipioNFSe, *, credencial_suportada: bool
) -> None:
    """Recusa o município que exige credencial de webservice quando o transporte não sabe enviá-la.

    Regra única da emissão (`emissor_do_registro`) e do preflight (`app/api/v2/preflight.py`): ter a credencial
    cadastrada não basta enquanto não houver mecanismo para levá-la ao município.
    """
    if municipio.exige_credencial_municipal and not credencial_suportada:
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.CREDENCIAL_SEM_MECANISMO,
            f"o município {municipio.codigo_ibge} exige credencial de webservice e o padrão ABRASF 2.04 não "
            "define como enviá-la; o transporte não escolhe um mecanismo por conta própria",
            pendencia=(
                "documentar no registro, com fonte oficial do município, o mecanismo da credencial "
                "e implementá-lo no transporte"
            ),
        )


async def _credencial(
    sessao: AsyncSession, *, cofre: Cofre, tenant_id: uuid.UUID, codigo_ibge: str, exigida: bool
) -> tuple[CredencialWs | None, str | None]:
    """Abre usuário/senha do cofre quando o município exige; devolve também a inscrição municipal."""
    registro = await credenciais.por_municipio(sessao, tenant_id=tenant_id, codigo_ibge=codigo_ibge)
    if registro is not None and not registro.ativa:
        # Inativa é tratada como ausente: foi desativada justamente para não ser mais usada.
        registro = None
    inscricao = None if registro is None else registro.inscricao_municipal
    if not exigida:
        return None, inscricao
    if registro is None:
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.CREDENCIAL_AUSENTE,
            f"o município {codigo_ibge} exige credencial de webservice e o tenant não tem uma ativa",
            pendencia="cadastrar a credencial municipal do tenant (usuário e senha do webservice)",
        )
    credencial = CredencialWs(
        usuario=credenciais.segredo(registro, "usuario_ws", cofre=cofre),
        senha=credenciais.segredo(registro, "senha_ws", cofre=cofre),
    )
    if not credencial.usuario or not credencial.senha:
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.CREDENCIAL_AUSENTE,
            f"a credencial do município {codigo_ibge} está sem usuário ou sem senha",
            pendencia="completar a credencial municipal do tenant",
        )
    return credencial, inscricao


async def emissor_do_registro(
    sessao: AsyncSession,
    *,
    codigo_ibge: str,
    ambiente: Ambiente,
    tenant_id: uuid.UUID,
    cofre: Cofre,
    credencial_suportada: bool,
    versao_soap: str = "1.1",
) -> Emissor:
    """Emissor ABRASF 2.04 do município pelo registro, sem passar pela decisão de rota.

    `credencial_suportada` diz se o transporte de quem chama sabe enviar credencial de webservice. Quando
    não sabe e o registro a exige, a recusa sai aqui — antes de abrir o cofre e antes de pedir ao tenant uma
    credencial que de nada serviria.
    """
    municipio = (
        await sessao.execute(select(MunicipioNFSe).where(MunicipioNFSe.codigo_ibge == codigo_ibge))
    ).scalar_one_or_none()
    if municipio is None:
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.MUNICIPIO_SEM_REGISTRO,
            f"município {codigo_ibge} sem registro de driver municipal em municipios_nfse",
            pendencia=(
                "registrar o município (provedor, URLs, fonte_url oficial) ou obter a Autorização "
                "de Uso dos Emissores Públicos para o contribuinte"
            ),
        )

    configuracao = configuracao_do_registro(municipio, ambiente=ambiente, versao_soap=versao_soap)
    conferir_mecanismo_de_credencial(municipio, credencial_suportada=credencial_suportada)
    credencial, inscricao = await _credencial(
        sessao,
        cofre=cofre,
        tenant_id=tenant_id,
        codigo_ibge=codigo_ibge,
        exigida=bool(municipio.exige_credencial_municipal),
    )
    return Emissor(
        rota="abrasf_2_04",
        motivo=f"município {codigo_ibge} atendido pelo driver ABRASF 2.04 (fonte: {municipio.fonte_url})",
        configuracao=configuracao,
        credencial=credencial,
        inscricao_municipal=inscricao,
    )


async def resolver_emissor(
    sessao: AsyncSession,
    *,
    decisao: DecisaoMunicipal,
    tenant_id: uuid.UUID,
    cofre: Cofre,
    credencial_suportada: bool,
    versao_soap: str = "1.1",
) -> Emissor:
    """Resolve o emissor da nota a partir da decisão amarrada e do registro do município."""
    rota = decisao.decisao
    if rota.permitido and rota.rota == "nacional":
        return Emissor(rota="nacional", motivo=rota.motivo)

    if rota.rota != "municipal":
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.ROTA_INDEFINIDA,
            rota.motivo,
            pendencia=rota.pendencia or "confirmar o parâmetro municipal em fonte oficial",
        )

    return await emissor_do_registro(
        sessao,
        codigo_ibge=decisao.codigo_ibge,
        ambiente=decisao.ambiente,
        tenant_id=tenant_id,
        cofre=cofre,
        credencial_suportada=credencial_suportada,
        versao_soap=versao_soap,
    )
