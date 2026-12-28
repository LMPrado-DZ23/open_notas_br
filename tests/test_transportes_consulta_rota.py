from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from app.api.v1 import transportes_consulta as rota
from app.certificates import service as certificados
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, RespostaSefaz, TransporteHTTP
from app.nfe.transporte_tenant import TransporteDoTenant
from app.transportes import reconciliacao
from app.transportes.reconciliacao import ResultadoReconciliacaoLocal
from lxml import etree

CHAVE = "5" * 44
TENANT = SimpleNamespace(id=uuid.uuid4(), api_key_prefix="onb_teste")
TRANSPORTE = SimpleNamespace()


class SessaoFalsa:
    def __init__(self, url: str | None = "https://consulta.invalid", documento=None) -> None:
        self.valores = [url, documento]
        self.commits = 0

    async def scalar(self, _consulta: object):
        return self.valores.pop(0)

    async def commit(self) -> None:
        self.commits += 1


def retorno(documento: str, *, cstat: str = "100", protocolo: bool = True) -> bytes:
    ns = (
        "http://www.portalfiscal.inf.br/cte"
        if documento == "cte"
        else "http://www.portalfiscal.inf.br/mdfe"
    )
    chave_tag = "chCTe" if documento == "cte" else "chMDFe"
    raiz = "retConsSitCTe" if documento == "cte" else "retConsSitMDFe"
    prot = "protCTe" if documento == "cte" else "protMDFe"
    protocolo_xml = (
        f'<{prot} versao="4.00"><infProt><{chave_tag}>{CHAVE}</{chave_tag}>'
        f"<nProt>135260000000001</nProt><cStat>{cstat}</cStat>"
        "<xMotivo>Motivo</xMotivo></infProt></" + prot + ">"
        if protocolo
        else ""
    )
    return (
        f'<{raiz} xmlns="{ns}"><tpAmb>2</tpAmb><cStat>{cstat}</cStat><xMotivo>Motivo</xMotivo>'
        f"{protocolo_xml}</{raiz}>"
    ).encode()


def resposta(documento: str, *, cstat: str = "100", protocolo: bool = True) -> RespostaSefaz:
    bruto = retorno(documento, cstat=cstat, protocolo=protocolo)
    return RespostaSefaz(xml=bruto, elemento=etree.fromstring(bruto))


def resultado(documento: str, *, autorizada: bool = True) -> ResultadoReconciliacaoLocal:
    return ResultadoReconciliacaoLocal(
        tenant_id=TENANT.id,
        documento_id=uuid.uuid4(),
        tipo_documento=documento,
        chave=CHAVE,
        cstat="100" if autorizada else "217",
        motivo="Motivo",
        autorizada=autorizada,
        protocolo="135260000000001" if autorizada else None,
        xml_autorizado=b"<proc />" if autorizada else None,
    )


async def preparar(monkeypatch, documento: str, *, url: str | None = "https://consulta.invalid"):
    sessao = SessaoFalsa(url=url, documento=object())

    async def circuito(_registro, _chave, acao, *, erros_transitorios):
        return await acao()

    async def consultar(_cliente, **_kwargs):
        return resposta(documento)

    monkeypatch.setattr(rota, "executar", circuito)
    modulo = rota._PERFIS[documento][2]
    monkeypatch.setattr(modulo, "consultar_situacao", consultar)

    async def aplicar(*_args, **_kwargs):
        return resultado(documento)

    monkeypatch.setattr(rota.reconciliacao, "aplicar_retorno", aplicar)
    return sessao


@pytest.mark.asyncio
@pytest.mark.parametrize("documento", ["cte", "mdfe"])
async def test_consulta_por_chave_reconcilia_com_resposta_sintetica(
    monkeypatch, documento: str
) -> None:
    sessao = await preparar(monkeypatch, documento)
    saida = await rota.consultar_por_chave(TENANT, sessao, TRANSPORTE, documento, CHAVE, "go", "2")
    assert saida.documento == documento
    assert saida.autorizada is True
    assert saida.protocolo == "135260000000001"


async def test_sem_endpoint_nao_inventa_url(monkeypatch) -> None:
    sessao = await preparar(monkeypatch, "cte", url=None)
    with pytest.raises(ErroDeCliente) as erro:
        await rota.consultar_por_chave(TENANT, sessao, TRANSPORTE, "cte", CHAVE, "GO", "2")
    assert erro.value.codigo == CodigoErro.TRANSMISSAO_NAO_DISPONIVEL


@pytest.mark.parametrize(
    ("exc", "codigo"),
    [
        (ErroTransporte("timeout"), CodigoErro.AUTORIZADOR_INACESSIVEL),
        # SOAP Fault é recusa do autorizador (502, não retentável), não falha de transporte.
        (ErroSefazDefinitivo("rejeitada"), CodigoErro.AUTORIZADOR_RECUSOU),
    ],
)
async def test_falha_do_autorizador_vira_erro_catalogado(monkeypatch, exc, codigo) -> None:
    sessao = SessaoFalsa(documento=object())

    async def circuito(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(rota, "executar", circuito)
    with pytest.raises(ErroDeCliente) as erro:
        await rota.consultar_por_chave(TENANT, sessao, TRANSPORTE, "cte", CHAVE, "GO", "2")
    assert erro.value.codigo == codigo


async def test_pedido_recusado_antes_de_sair_vira_pedido_invalido(monkeypatch) -> None:
    """`ValueError` antes do envio (ex.: URL da tabela sem https, recusada pelo `ClienteSefaz`)."""
    sessao = SessaoFalsa(documento=object())

    async def circuito(*_args, **_kwargs):
        raise ValueError("URL de webservice precisa ser https")

    monkeypatch.setattr(rota, "executar", circuito)
    with pytest.raises(ErroDeCliente) as erro:
        await rota.consultar_por_chave(TENANT, sessao, TRANSPORTE, "cte", CHAVE, "GO", "2")
    assert erro.value.codigo == CodigoErro.PEDIDO_INVALIDO
    assert sessao.commits == 0


async def test_resposta_com_chave_divergente_nao_persiste(monkeypatch) -> None:
    sessao = SessaoFalsa(documento=object())
    bruto = retorno("cte").replace(CHAVE.encode(), b"6" * 44)

    async def circuito(*_args, **_kwargs):
        return RespostaSefaz(xml=bruto, elemento=etree.fromstring(bruto))

    monkeypatch.setattr(rota, "executar", circuito)
    with pytest.raises(ErroDeCliente) as erro:
        await rota.consultar_por_chave(TENANT, sessao, TRANSPORTE, "cte", CHAVE, "GO", "2")
    assert erro.value.codigo == CodigoErro.PEDIDO_INVALIDO
    assert "chave" in str(erro.value)
    assert sessao.commits == 0


async def test_dependency_de_transporte_exige_certificado_na_primeira_chamada(monkeypatch) -> None:
    async def sem_certificado(_sessao, _tenant):
        return None

    monkeypatch.setattr(certificados, "ativo", sem_certificado)
    # A dependência não toca o cofre; a recusa vem na primeira chamada de rede, antes de conectar.
    transporte = await rota.obter_transporte_consulta(
        TENANT, SessaoFalsa(), SimpleNamespace(), "cte", "2"
    )
    with pytest.raises(ErroDeCliente) as erro:
        await transporte.enviar(url="https://consulta.invalid", corpo=b"<x/>", timeout_s=1)
    assert erro.value.codigo == CodigoErro.CERTIFICADO_AUSENTE


async def test_dependency_monta_transporte_com_certificado_injetado(monkeypatch) -> None:
    class CertificadoFalso:
        def ssl_context(self):
            return object()

    async def certificado_ativo(_sessao, _tenant):
        return object()

    async def abrir_certificado(*_args, **_kwargs):
        return CertificadoFalso()

    monkeypatch.setattr(certificados, "ativo", certificado_ativo)
    monkeypatch.setattr(certificados, "abrir_para_uso", abrir_certificado)

    transporte = await rota.obter_transporte_consulta(
        TENANT, SessaoFalsa(), SimpleNamespace(), "mdfe", "2"
    )

    assert isinstance(transporte, TransporteDoTenant)
    assert transporte._soap_action == rota._PERFIS["mdfe"][2].SERVICO.acao
    assert isinstance(await transporte.abrir(), TransporteHTTP)


@pytest.mark.parametrize(
    ("exc", "codigo"),
    [
        (
            reconciliacao.DocumentoNaoEncontrado("ausente"),
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
        ),
        (reconciliacao.RetornoInconsistente("inconsistente"), CodigoErro.PEDIDO_INVALIDO),
    ],
)
async def test_reconciliacao_cataloga_documento_ou_retorno_invalido(
    monkeypatch, exc: Exception, codigo: CodigoErro
) -> None:
    sessao = await preparar(monkeypatch, "cte")

    async def falhar(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(rota.reconciliacao, "aplicar_retorno", falhar)
    with pytest.raises(ErroDeCliente) as erro:
        await rota.consultar_por_chave(TENANT, sessao, TRANSPORTE, "cte", CHAVE, "GO", "2")

    assert erro.value.codigo == codigo
