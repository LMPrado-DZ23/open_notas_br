"""Apoio dos testes da rota municipal ABRASF 2.04 ligada à emissão (`app/nfse/emissao_municipal.py`).

Município **fictício** (`9999901`, URL `.test`) e retornos sintéticos no leiaute oficial — o driver valida
cada retorno contra a errata do XSD, então um retorno fora do schema faria o teste falhar. Nenhum teste
fala com prefeitura: o transporte é o dublê `TransporteMunicipal` ou o servidor mTLS local.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from app.db.models.municipio import EncodingXML, MunicipioNFSe, ProvedorNFSe
from app.db.models.tenant import TenantFiscalConfig
from app.nfse.abrasf204.esquema import NS_NFSE
from app.nfse.abrasf204.soap import Operacao
from lxml import etree
from sqlalchemy import delete, select
from sqlalchemy.exc import DBAPIError

from tests.apoio_abrasf204 import (
    CNPJ_PRESTADOR,
    FONTE_FICTICIA,
    IBGE_FICTICIO,
    URL_FICTICIA,
    comp_nfse,
    dados_enviados,
    envelope_soap,
    lista_erros,
    lista_erros_lote,
    resposta,
)

URL_PRODUCAO = "https://nfse-producao.municipio-ficticio.test/ws"
SERIE = "A1"
NUMERO_NFSE = "2026000001"
CHAVE = f"NFSE-{IBGE_FICTICIO}-{NUMERO_NFSE}"
#: Declarações do RPS que a configuração precisa trazer (nada é presumido pela rota municipal).
EXTRA_MUNICIPAL = {
    "item_lista_servico": "01.07",
    "exigibilidade_iss": 1,
    # Exigível pede o município de incidência (E311); um código real do IBGE, que não é o do município fictício.
    "municipio_incidencia": "5208707",
    "iss_retido": False,
    "incentivo_fiscal": False,
}


async def registrar_municipio(sessao, codigo: str = IBGE_FICTICIO, **campos) -> MunicipioNFSe:
    """Cria ou atualiza o registro fictício. `municipios_nfse` não é truncada entre testes."""
    valores: dict[str, Any] = {
        "nome": "Municipio Ficticio",
        "uf": "GO",
        "provedor": ProvedorNFSe.ABRASF_2_04,
        "versao_layout": "2.04",
        "url_homologacao": URL_FICTICIA,
        "url_producao": URL_PRODUCAO,
        "encoding": EncodingXML.UTF8,
        "exige_credencial_municipal": False,
        "assina_rps": True,
        "assina_lote": True,
        "fonte_url": FONTE_FICTICIA,
        "namespace_xml": None,
        "homologado": False,
    }
    valores.update(campos)
    municipio = (
        await sessao.execute(select(MunicipioNFSe).where(MunicipioNFSe.codigo_ibge == codigo))
    ).scalar_one_or_none()
    if municipio is None:
        municipio = MunicipioNFSe(codigo_ibge=codigo)
        sessao.add(municipio)
    for nome, valor in valores.items():
        setattr(municipio, nome, valor)
    await sessao.commit()
    return municipio


async def remover_municipio(sessao, codigo: str) -> None:
    await sessao.execute(delete(MunicipioNFSe).where(MunicipioNFSe.codigo_ibge == codigo))
    await sessao.commit()


async def criar_tenant(cliente, *, slug: str | None = None) -> dict[str, Any]:
    criado = await cliente.post(
        "/v1/tenants",
        json={"slug": slug or f"municipal-{uuid.uuid4().hex[:8]}", "nome": "Prestador Municipal"},
    )
    assert criado.status_code == 201, criado.text
    return criado.json()


def cabecalho(tenant: dict[str, Any]) -> dict[str, str]:
    return {"X-API-Key": tenant["api_key"]}


async def configurar_municipal(
    cliente,
    sessao,
    tenant: dict[str, Any],
    *,
    codigo: str = IBGE_FICTICIO,
    ambiente: str = "homologacao",
    extra: dict[str, Any] | None = None,
    **campos: Any,
) -> None:
    """Configuração fiscal com a decisão de rota **municipal**: não aderente, parâmetro confirmado."""
    resposta_put = await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": codigo,
            "regime_inicio": "2020-01-01",
            "municipio_nome": "Municipio Ficticio",
            "uf": "GO",
            "ambiente": ambiente,
            "aderente_emissor_nacional": False,
            "regime_tributario": 3,
            "simples_nacional": False,
            "serie_dps": SERIE,
            "inscricao_municipal": "12345",
            **campos,
        },
        headers=cabecalho(tenant),
    )
    assert resposta_put.status_code == 200, resposta_put.text
    config = (
        await sessao.execute(
            select(TenantFiscalConfig).where(
                TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"])
            )
        )
    ).scalar_one()
    # Sem rota de API para isto, como no nacional: a confirmação do parâmetro é ato de operação.
    config.aderente_confirmado_em = datetime.now(UTC)
    config.aderente_fonte = "https://municipio-ficticio.test/parametros"
    config.extra = dict(EXTRA_MUNICIPAL) if extra is None else extra
    await sessao.commit()


async def enviar_certificado(cliente, tenant: dict[str, Any], pfx: bytes, senha: bytes) -> None:
    resposta_post = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("a1.pfx", pfx, "application/x-pkcs12")},
        data={"senha": senha.decode(), "apelido": "a1"},
        headers=cabecalho(tenant),
    )
    assert resposta_post.status_code == 201, resposta_post.text


async def emitir(cliente, tenant: dict[str, Any], chave: str, **campos: Any):
    return await cliente.post(
        "/v1/emissoes",
        json={"valor": "1500.00", "descricao": "Suporte técnico em informática", **campos},
        headers={**cabecalho(tenant), "Idempotency-Key": chave},
    )


# ---------------------------------------------------------------------------------------------
# Retornos no leiaute oficial
# ---------------------------------------------------------------------------------------------
def gerar_ok(numero: str = NUMERO_NFSE, *, rps: int = 1, alerta: str = "") -> bytes:
    return envelope_soap(
        Operacao.GERAR_NFSE,
        resposta(
            "GerarNfseResposta", f"<ListaNfse>{comp_nfse(numero, rps=rps)}{alerta}</ListaNfse>"
        ),
    )


def gerar_recusado(*codigos: str) -> bytes:
    return envelope_soap(Operacao.GERAR_NFSE, resposta("GerarNfseResposta", lista_erros(*codigos)))


def consulta_ok(numero: str = NUMERO_NFSE, *, rps: int = 1, cancelada: bool = False) -> bytes:
    return envelope_soap(
        Operacao.CONSULTAR_NFSE_POR_RPS,
        resposta("ConsultarNfseRpsResposta", comp_nfse(numero, rps=rps, cancelada=cancelada)),
    )


def consulta_sem_nota() -> bytes:
    return envelope_soap(
        Operacao.CONSULTAR_NFSE_POR_RPS, resposta("ConsultarNfseRpsResposta", lista_erros("E92"))
    )


CONFIRMACAO_CANCELAMENTO = (
    '<RetCancelamento><NfseCancelamento versao="2.04"><Confirmacao><Pedido><InfPedidoCancelamento>'
    f"<IdentificacaoNfse><Numero>{NUMERO_NFSE}</Numero><CpfCnpj><Cnpj>{CNPJ_PRESTADOR}</Cnpj></CpfCnpj>"
    f"<CodigoMunicipio>{IBGE_FICTICIO}</CodigoMunicipio></IdentificacaoNfse>"
    "<CodigoCancelamento>1</CodigoCancelamento></InfPedidoCancelamento></Pedido>"
    "<DataHora>2026-12-10T15:00:00</DataHora></Confirmacao></NfseCancelamento></RetCancelamento>"
)


def cancelamento_ok() -> bytes:
    return envelope_soap(
        Operacao.CANCELAR_NFSE, resposta("CancelarNfseResposta", CONFIRMACAO_CANCELAMENTO)
    )


def cancelamento_recusado() -> bytes:
    return envelope_soap(
        Operacao.CANCELAR_NFSE, resposta("CancelarNfseResposta", lista_erros("E79"))
    )


def numero_do_rps(corpo: bytes, operacao: Operacao) -> int:
    """`IdentificacaoRps/Numero` do pedido, como o município leria."""
    _, dados = dados_enviados({"corpo": corpo}, operacao)
    return int(dados.findtext(f".//{{{NS_NFSE}}}IdentificacaoRps/{{{NS_NFSE}}}Numero"))


def dados_do_envio(corpo: bytes, operacao: Operacao) -> etree._Element:
    return dados_enviados({"corpo": corpo}, operacao)[1]


#: Teto de `TransporteMunicipal.segurar`: estoura se a outra requisição nunca chegar (regressão), não por lentidão.
PRAZO_DA_ESPERA_S = 60


class TransporteMunicipal:
    """Dublê do webservice: uma fila de respostas por operação; registra cada envio.

    Cada item da fila é `bytes` (devolvido), `Exception` (levantada) ou função `corpo -> bytes`. O último
    item da fila se repete.
    """

    def __init__(self, **respostas: Any) -> None:
        self.respostas: dict[str, list[Any]] = {
            operacao: list(itens) if isinstance(itens, list) else [itens]
            for operacao, itens in respostas.items()
        }
        self.envios: list[dict[str, Any]] = []
        self.esperas: dict[str, Callable[[], Awaitable[object]]] = {}

    def segurar(self, operacao: str, espera: Callable[[], Awaitable[object]]) -> None:
        """Cada chamada `operacao` fica na rede até `espera()` terminar (uma barreira, um evento).

        A ordem entre requisições simultâneas sai de evento, não de relógio: um `sleep` "suficiente" deixa de
        bastar numa máquina carregada. O prazo só transforma em falha uma espera que nunca se cumpre.
        """
        self.esperas[operacao] = espera

    def operacoes(self) -> list[str]:
        return [envio["operacao"] for envio in self.envios]

    async def enviar(self, *, url, corpo, acao_soap, versao_soap, credencial) -> bytes:
        operacao = acao_soap.rsplit("/", 1)[1]
        self.envios.append(
            {
                "operacao": operacao,
                "url": url,
                "corpo": corpo,
                "acao_soap": acao_soap,
                "versao_soap": versao_soap,
                "credencial": credencial,
            }
        )
        espera = self.esperas.get(operacao)
        if espera is not None:
            async with asyncio.timeout(PRAZO_DA_ESPERA_S):
                await espera()
        fila = self.respostas[operacao]
        item = fila.pop(0) if len(fila) > 1 else fila[0]
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(corpo)
        return item


# ---------------------------------------------------------------------------------------------
# Lote de RPS (RecepcionarLoteRps / ConsultarLoteRps)
# ---------------------------------------------------------------------------------------------
PROTOCOLO = "PROTO-0001"


def numero_nfse(rps: int) -> str:
    """Número da NFS-e que o município gera para o RPS `rps` nos retornos sintéticos."""
    return f"20260000{rps:02d}"


def chave_do_rps(rps: int) -> str:
    return f"NFSE-{IBGE_FICTICIO}-{numero_nfse(rps)}"


async def enviar_lote(
    cliente, tenant: dict[str, Any], chave: str, *, itens: int = 2, **campos: Any
):
    """`POST /v1/nfse/lotes-rps` com `itens` serviços."""
    return await cliente.post(
        "/v1/nfse/lotes-rps",
        json={
            "itens": [
                {"valor": f"{100 + n}.00", "descricao": f"Serviço {n + 1} do lote"}
                for n in range(itens)
            ],
            **campos,
        },
        headers={**cabecalho(tenant), "Idempotency-Key": chave},
    )


def recepcao_ok(protocolo: str = PROTOCOLO, numero_lote: int = 1) -> bytes:
    return envelope_soap(
        Operacao.RECEPCIONAR_LOTE_RPS,
        resposta(
            "EnviarLoteRpsResposta",
            f"<NumeroLote>{numero_lote}</NumeroLote>"
            "<DataRecebimento>2026-12-10T10:00:00</DataRecebimento>"
            f"<Protocolo>{protocolo}</Protocolo>",
        ),
    )


def recepcao_recusada(*codigos: str) -> bytes:
    return envelope_soap(
        Operacao.RECEPCIONAR_LOTE_RPS, resposta("EnviarLoteRpsResposta", lista_erros(*codigos))
    )


def consulta_lote(situacao: int, conteudo: str = "") -> bytes:
    return envelope_soap(
        Operacao.CONSULTAR_LOTE_RPS,
        resposta("ConsultarLoteRpsResposta", f"<Situacao>{situacao}</Situacao>{conteudo}"),
    )


def lote_processado(*rps: int) -> bytes:
    """Situação 4 com uma NFS-e por RPS, na ordem dada (a ordem do retorno não é a do envio)."""
    notas = "".join(comp_nfse(numero_nfse(n), rps=n) for n in rps)
    return consulta_lote(4, f"<ListaNfse>{notas}</ListaNfse>")


def lote_com_erro(*pares: tuple[int, str]) -> bytes:
    return consulta_lote(3, lista_erros_lote(*pares))


def lote_sincrono_ok(*rps: int, numero_lote: int = 1) -> bytes:
    """`EnviarLoteRpsSincronoResposta`: as NFS-e voltam na própria chamada, uma por RPS."""
    notas = "".join(comp_nfse(numero_nfse(n), rps=n) for n in rps)
    return envelope_soap(
        Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO,
        resposta(
            "EnviarLoteRpsSincronoResposta",
            f"<NumeroLote>{numero_lote}</NumeroLote><ListaNfse>{notas}</ListaNfse>",
        ),
    )


def lote_sincrono_recusado(*pares: tuple[int, str]) -> bytes:
    return envelope_soap(
        Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO,
        resposta("EnviarLoteRpsSincronoResposta", lista_erros_lote(*pares)),
    )


class QuedaDoProcesso(BaseException):
    """Cancelamento ou queda do processo no meio da requisição: não é `Exception`, ninguém a trata."""


def _tem_queda(erro: BaseException | None, vistos: set[int] | None = None) -> bool:
    vistos = vistos if vistos is not None else set()
    if erro is None or id(erro) in vistos:
        return False
    vistos.add(id(erro))
    return (
        isinstance(erro, QuedaDoProcesso)
        or any(_tem_queda(e, vistos) for e in getattr(erro, "exceptions", ()))
        or _tem_queda(erro.__cause__, vistos)
        or _tem_queda(erro.__context__, vistos)
    )


async def derrubada(chamada) -> None:
    """Executa a requisição e exige que ela tenha sido interrompida pela `QuedaDoProcesso` (o cliente ASGI a embrulha)."""
    try:
        await chamada
    except BaseException as erro:
        assert _tem_queda(erro), f"interrompida por outra causa: {erro!r}"
        return
    raise AssertionError("a requisição terminou sem a queda esperada")


# ---------------------------------------------------------------------------------------------
# Trava e rede
# ---------------------------------------------------------------------------------------------
async def travada(sessao, modelo: Any, linha_id: uuid.UUID) -> bool:
    """A linha está travada por outra transação agora? (`FOR UPDATE NOWAIT` de uma sessão à parte)."""
    try:
        await sessao.execute(
            select(modelo.id).where(modelo.id == linha_id).with_for_update(nowait=True)
        )
    except DBAPIError:
        return True
    finally:
        await sessao.rollback()
    return False


def sondar_travas(transporte: TransporteMunicipal, operacao: str, sonda) -> list[Any]:
    """A cada chamada `operacao` ao município, roda `sonda()` (que diz o que está travado) antes da resposta.

    Prova a regra "trava não atravessa a rede": o que a sonda achar travado durante a chamada é defeito.
    """
    achados: list[Any] = []
    original = transporte.enviar

    async def enviar(**kwargs):
        if kwargs["acao_soap"].rsplit("/", 1)[1] == operacao:
            achados.append(await sonda())
        return await original(**kwargs)

    transporte.enviar = enviar
    return achados
