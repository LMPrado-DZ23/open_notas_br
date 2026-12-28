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
from app.nfe.transporte import ErroTransporte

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
