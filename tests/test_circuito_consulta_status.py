"""A chave do circuito é a do endereço chamado: UF, ambiente, modelo e serviço (§85).

Homologação e produção são servidores diferentes, e cada modelo tem o seu: cinco falhas na homologação de uma UF não
podem parar a emissão de produção dela. Estes testes provam o escopo da chave, não a implementação do circuito (que já
tem testes próprios).
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from app.core.resiliencia import chave_municipio, chave_sefaz, registro_padrao
from app.db.models.enums import AmbienteFiscal
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.transporte import ErroTransporte, ErroTransporteDaEmpresa

from tests.consumidor_comum import criar_consumidor, criar_tenant, ligar_admin, vincular

RAIZ = Path(__file__).resolve().parents[1]


def test_a_chave_separa_uf_ambiente_modelo_e_servico() -> None:
    base = chave_sefaz("go", "autorizacao", ambiente="1", modelo="55")
    assert base == "sefaz:GO:producao:55:autorizacao"
    outras = {
        chave_sefaz("SP", "autorizacao", ambiente="1", modelo="55"),
        chave_sefaz("GO", "status", ambiente="1", modelo="55"),
        chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55"),
        chave_sefaz("GO", "autorizacao", ambiente="1", modelo="65"),
    }
    assert len(outras) == 4 and base not in outras
    assert chave_municipio("5200258", "emitir", ambiente="1") == "municipio:5200258:producao:emitir"


@pytest.mark.parametrize(
    ("codigo", "nome"),
    [("1", AmbienteFiscal.PRODUCAO), ("2", AmbienteFiscal.HOMOLOGACAO)],
)
def test_nome_e_tpamb_do_mesmo_ambiente_sao_o_mesmo_circuito(codigo, nome) -> None:
    por_codigo = chave_sefaz("GO", "status", ambiente=codigo, modelo="55")
    assert por_codigo == chave_sefaz("GO", "status", ambiente=nome, modelo="55")
    assert por_codigo == chave_sefaz("GO", "status", ambiente=nome.value, modelo="55")


@pytest.mark.parametrize("ambiente", ["simulacao", "3", ""])
def test_ambiente_fora_do_dominio_e_erro(ambiente) -> None:
    with pytest.raises(ValueError):
        chave_sefaz("GO", "status", ambiente=ambiente, modelo="55")
    with pytest.raises(ValueError):
        chave_municipio("5200258", "emitir", ambiente=ambiente)


def test_cte_os_divide_com_o_cte_so_o_circuito_do_endereco_comum() -> None:
    """Consulta, status e evento do 67 são os endereços do 57; a recepção é outra, e o `servico` a separa."""
    linhas = json.loads((RAIZ / "data/endpoints_cte_oficial.json").read_text(encoding="utf-8"))
    enderecos = {(x["modelo"], x["uf"], x["ambiente"], x["servico"]): x["url"] for x in linhas}
    comuns = [
        (chave, url)
        for chave, url in enderecos.items()
        if chave[0] == "67" and ("57", *chave[1:]) in enderecos
    ]
    assert comuns
    assert all(enderecos["57", *chave[1:]] == url for chave, url in comuns)
    assert chave_sefaz("GO", "consulta", ambiente="1", modelo="67") == chave_sefaz(
        "GO", "consulta", ambiente="1", modelo="57"
    )


def test_nenhuma_chamada_fixa_o_ambiente_do_circuito() -> None:
    """O `mypy` pega a chamada sem `ambiente`; a que o fixa num literal juntaria os dois de novo."""
    nomes = {"chave_sefaz", "chave_municipio", "circuito_nacional", "chave_da_emissao"}
    vistas, fixas = 0, []
    for arquivo in (RAIZ / "app").rglob("*.py"):
        for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
            if isinstance(no, ast.Call) and isinstance(no.func, ast.Name) and no.func.id in nomes:
                vistas += 1
                ambiente = next((k.value for k in no.keywords if k.arg == "ambiente"), None)
                if ambiente is None or isinstance(ambiente, ast.Constant):
                    fixas.append(f"{arquivo.name}:{no.lineno}")
    assert vistas > 20 and fixas == []


class _ForaDoAr:
    def __init__(self) -> None:
        self.urls: list[str] = []

    async def enviar(self, *, url: str, **_: object) -> bytes:
        self.urls.append(url)
        raise ErroTransporte("sem resposta")


async def test_homologacao_fora_nao_para_a_producao_nem_a_nfce(
    cliente, app_teste, tenant_pronto, sessao_db
) -> None:
    """Pela rota: com o circuito da homologação da NF-e aberto, a produção e a NFC-e ainda chamam o autorizador."""
    from app.api.v1 import nfe_emissao

    from tests.nfe_comum import habilitar_producao

    for modelo, ambiente in (("55", "1"), ("65", "2")):
        sessao_db.add(
            WebserviceSefaz(
                uf="GO",
                modelo=modelo,
                ambiente=ambiente,
                servico=ServicoSefaz.NFE_STATUS,
                url=f"https://{modelo}-{ambiente}.invalido/ws",
                versao_soap="1.2",
                fonte_url="https://fonte.invalida",
            )
        )
    await sessao_db.commit()
    await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "nfe")
    transporte = _ForaDoAr()
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: transporte
    registro_padrao.resetar()
    homologacao = registro_padrao.obter(chave_sefaz("GO", "status", ambiente="2", modelo="55"))
    for _ in range(homologacao.limite_falhas):
        homologacao.registrar_falha()

    async def urls(caminho: str, ambiente: str) -> set[str]:
        transporte.urls.clear()
        resposta = await cliente.get(
            caminho,
            params={"uf": "GO", "ambiente": ambiente},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 504, resposta.text
        return set(transporte.urls)

    try:
        assert await urls("/v1/nfe/status", "2") == set()
        assert await urls("/v2/nfe/status-servico", "homologacao") == set()
        assert await urls("/v1/nfe/status", "1") == {"https://55-1.invalido/ws"}
        assert await urls("/v2/nfce/status-servico", "homologacao") == {"https://65-2.invalido/ws"}
    finally:
        registro_padrao.resetar()


class _Autorizador:
    """Responde o que a empresa da vez provoca; conta quem chegou até ele."""

    def __init__(self) -> None:
        self.resposta: bytes | Exception = b""
        self.chamadas = 0

    async def enviar(self, **_: object) -> bytes:
        self.chamadas += 1
        if isinstance(self.resposta, Exception):
            raise self.resposta
        return self.resposta


async def _duas_empresas(cliente, app_teste, sessao_db) -> tuple[dict, dict, _Autorizador]:
    """Uma empresa de cada consumidor, com o mesmo endereço de status."""
    from app.api.v1 import nfe_emissao

    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            modelo="55",
            ambiente="2",
            servico=ServicoSefaz.NFE_STATUS,
            url="https://55-2.invalido/ws",
            versao_soap="1.2",
            fonte_url="https://fonte.invalida",
        )
    )
    await sessao_db.commit()
    ligar_admin(app_teste)
    empresas = [
        await criar_tenant(cliente, await criar_consumidor(cliente), escopos=["leitura", "emissao"])
        for _ in range(2)
    ]
    autorizador = _Autorizador()
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: autorizador
    return empresas[0], empresas[1], autorizador


async def _status(cliente, empresa: dict) -> str:
    resposta = await cliente.get(
        "/v1/nfe/status", params={"uf": "GO", "ambiente": "2"}, headers=empresa["cab"]
    )
    assert resposta.status_code == 504, resposta.text
    return resposta.json()["detail"]


@pytest.fixture
def circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.mark.parametrize(
    "resposta",
    [
        b"<html><body>manutencao</body></html>",
        ErroTransporteDaEmpresa("HTTP 403"),
        ErroTransporte("HTTP 503"),
        TimeoutError("sem resposta"),
    ],
    ids=["pagina-com-200", "recusa", "5xx", "tempo-esgotado"],
)
async def test_o_circuito_da_empresa_e_so_dela(
    cliente, app_teste, sessao_db, circuitos_limpos, resposta
) -> None:
    """Pela rota: cada empresa encontra o próprio circuito."""
    falha, atende, autorizador = await _duas_empresas(cliente, app_teste, sessao_db)
    autorizador.resposta = resposta
    detalhes = [await _status(cliente, falha) for _ in range(7)]
    limite = registro_padrao.obter(chave_sefaz("GO", "status", ambiente="2", modelo="55"))
    assert ["circuito aberto" in d for d in detalhes] == [False] * limite.limite_falhas + [True] * 2

    autorizador.chamadas = 0
    assert "circuito aberto" not in await _status(cliente, atende)
    assert autorizador.chamadas >= 1


@pytest.mark.parametrize(
    ("resposta", "para_todas"),
    [
        (TimeoutError("sem resposta"), True),
        (b"<html><body>manutencao</body></html>", True),
        (ErroTransporteDaEmpresa("HTTP 403"), False),
    ],
    ids=["tempo-esgotado", "pagina-com-200", "recusa"],
)
async def test_o_circuito_comum_fala_do_autorizador(
    cliente, app_teste, sessao_db, circuitos_limpos, resposta, para_todas
) -> None:
    """A recusa fala de quem chamou; a página no lugar do serviço, para todos, fala dele."""
    uma, outra, autorizador = await _duas_empresas(cliente, app_teste, sessao_db)
    terceira = await criar_tenant(
        cliente, await criar_consumidor(cliente), escopos=["leitura", "emissao"]
    )
    autorizador.resposta = resposta
    for empresa in (uma, uma, uma, outra, outra):
        assert "circuito aberto" not in await _status(cliente, empresa)
    autorizador.chamadas = 0
    assert ("circuito aberto" in await _status(cliente, terceira)) is para_todas
    assert (autorizador.chamadas == 0) is para_todas


async def test_status_da_v1_com_soap_fault_e_502_e_repetir_e_seguro(
    cliente, app_teste, tenant_pronto, sessao_db
) -> None:
    """O status da NF-e pela v1 só lê: o Fault é 502, com `retryable` (antes, a exceção saía crua: 500)."""
    from app.api.v1 import nfe_emissao

    # O endpoint do status da NF-e em homologação já vem do `tenant_pronto`.
    class ComFault:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return (
                b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
                b"<soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
                b"<soap:Reason><soap:Text>falha</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
            )

    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: ComFault()
    registro_padrao.resetar()
    try:
        resposta = await cliente.get(
            "/v1/nfe/status",
            params={"uf": "GO", "ambiente": "2"},
            headers=tenant_pronto["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
        registro_padrao.resetar()
    assert resposta.status_code == 502, resposta.text
    assert (resposta.json()["codigo"], resposta.json()["retryable"]) == (
        "AUTORIZADOR_RECUSOU",
        True,
    )


async def test_circuito_de_empresas_com_vinculo(
    cliente, app_teste, sessao_db, circuitos_limpos
) -> None:
    """Pela rota: o dono e o vinculado, cada um na sua empresa."""
    dele, de_outro, autorizador = await _duas_empresas(cliente, app_teste, sessao_db)
    escritorio = await criar_consumidor(cliente)
    propria = await criar_tenant(cliente, escritorio, escopos=["leitura", "emissao"])
    vinculos = [
        await vincular(cliente, empresa, escritorio, ["leitura"]) for empresa in (dele, de_outro)
    ]
    autorizador.resposta = TimeoutError("sem resposta")
    for credencial in (propria, *vinculos) * 5:
        await _status(cliente, credencial)
    chave = chave_sefaz("GO", "status", ambiente="2", modelo="55")
    assert registro_padrao.estados()[chave] == "fechado"
    assert registro_padrao.empresas_paradas()[chave] == 3

    terceira = await criar_tenant(
        cliente, await criar_consumidor(cliente), escopos=["leitura", "emissao"]
    )
    autorizador.chamadas = 0
    assert "circuito aberto" not in await _status(cliente, terceira)
    assert autorizador.chamadas >= 1
