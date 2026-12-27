"""O regime do prestador decide a rota da NFS-e municipal em um ponto só (`servico.decidir_rota_da_emissao`).

A tabela cruza o regime do pedido (ausente na v1; `opSimpNac` 1, 2 e 3 no `/v2`), o regime do cadastro (MEI, ME/EPP,
normal, sem `regime_inicio` e vigência trocando no mês), a competência (mês corrente, mês anterior e antes de 11/2026) e o
caminho (unitária, lote e substituição). O desfecho esperado de cada célula vem das regras escritas aqui, independentes
do código: a E0039 (MEI pelo nacional; ME/EPP do Simples pelo nacional a partir da competência 11/2026; o resto, num
município não aderente confirmado, pelo município), a vigência do cadastro e a recusa da divergência entre pedido e
cadastro.

Os testes `test_critico_*` e `test_alto_*` reproduzem as sondas da revisão do trem 2 (2026-12-24): o pedido municipal que
saía como NFS-e nacional, o lote que transmitia nota da rota nacional e a unitária de mês anterior recusada com o regime
declarado.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from app.api.v1 import emissoes
from app.api.v2 import nfse_municipal as rotas_municipais
from app.core.fiscal import hoje_em_brasilia
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import TenantFiscalConfig
from app.nfse import servico
from app.nfse.abrasf204.soap import Operacao
from app.nfse.adapter import SefinMockAdapter
from app.nfse.regime import Regime
from app.nfse.resiliencia import registro_padrao
from app.nfse.roteamento import DecisaoRota
from sqlalchemy import select, update

from tests.apoio_emissao_municipal import (
    TransporteMunicipal,
    cancelamento_ok,
    configurar_municipal,
    consulta_sem_nota,
    dados_do_envio,
    enviar_certificado,
    gerar_ok,
    recepcao_ok,
    registrar_municipio,
)
from tests.contrato_v2_transportes_comum import contar
from tests.nfe_comum import tenant_com_escopo
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfse_municipal_v2 import (
    BASE,
    FORTALEZA,
    LOTES,
    N,
    _cabecalho,
    corpo,
    emitir,
    lote,
    substituicao_ok,
    substituta,
)

#: Operações do município que transmitem uma nota.
TRANSMITE = {"GerarNfse", "RecepcionarLoteRps", "RecepcionarLoteRpsSincrono", "SubstituirNfse"}

# ------------------------------------------------------------------------------------- as regras, escritas aqui

ANTES_DA_OBRIGACAO = date(2026, 10, 15)


def _competencia(nome: str) -> date:
    hoje = hoje_em_brasilia()
    if nome == "corrente":
        return hoje
    if nome == "anterior":
        return hoje.replace(day=1) - timedelta(days=1)
    return ANTES_DA_OBRIGACAO


def _cadastro_na_data(cadastro: str, competencia: str) -> str | None:
    """O `opSimpNac` que o cadastro declara para a data, ou `None` quando ele não diz."""
    if cadastro == "mei":
        return "2"
    if cadastro == "me_epp":
        return "3"
    if cadastro == "normal":
        return "1"
    if cadastro == "sem_inicio":
        return "1" if competencia == "corrente" else None
    return (
        "1" if competencia == "corrente" else "3"
    )  # trocando: ME/EPP até o mês passado, normal desde este


def _rota(op_simp_nac: str, competencia: str) -> str:
    if op_simp_nac == "2":
        return "nacional"
    if op_simp_nac == "3" and competencia != "antes":
        return "nacional"
    return "municipal"


def esperado(pedido: str | None, cadastro: str, competencia: str) -> tuple[str, str]:
    """`("municipal", OptanteSimplesNacional)` ou `("recusa", trecho da mensagem)`."""
    no_cadastro = _cadastro_na_data(cadastro, competencia)
    if pedido is None:
        if no_cadastro is None:
            return "recusa", "regime_inicio"
        declarado = no_cadastro
    else:
        if no_cadastro is not None and pedido != no_cadastro:
            # Regime diferente do que o cadastro sabe para a data, leve ele à mesma rota ou não (E0160): recusado pelo
            # que o cadastro diz, antes da cota e do registro.
            return "recusa", "regime do cadastro"
        declarado = pedido
    if _rota(declarado, competencia) == "nacional":
        return "recusa", "opSimpNac" if pedido is not None else ""
    return "municipal", "2" if declarado == "1" else "1"


CADASTROS = ("mei", "me_epp", "normal", "sem_inicio", "trocando")
COMPETENCIAS = ("corrente", "anterior", "antes")
CELULAS_V2 = [(p, c, k) for p in ("1", "2", "3") for c in CADASTROS for k in COMPETENCIAS]
CELULAS_V1 = [(None, c, k) for c in CADASTROS for k in COMPETENCIAS]


async def _cadastrar(sessao, cadastro: str) -> None:
    inicio_do_mes = hoje_em_brasilia().replace(day=1)
    valores: dict[str, Any] = {
        "mei": {"simples_nacional": True, "optante_mei": True, "regime_inicio": date(2020, 1, 1)},
        "me_epp": {
            "simples_nacional": True,
            "optante_mei": False,
            "regime_inicio": date(2020, 1, 1),
        },
        "normal": {
            "simples_nacional": False,
            "optante_mei": False,
            "regime_inicio": date(2020, 1, 1),
        },
        "sem_inicio": {"simples_nacional": False, "optante_mei": False, "regime_inicio": None},
        "trocando": {
            "simples_nacional": False,
            "optante_mei": False,
            "regime_inicio": inicio_do_mes,
            "regimes_anteriores": [
                {
                    "inicio": "2020-01-01",
                    "fim": (inicio_do_mes - timedelta(days=1)).isoformat(),
                    "simples_nacional": True,
                    "optante_mei": False,
                }
            ],
        },
    }[cadastro]
    valores.setdefault("regimes_anteriores", None)
    await sessao.execute(update(TenantFiscalConfig).values(**valores))
    await sessao.commit()


def test_a_tabela_tem_as_celulas_e_os_desfechos_esperados() -> None:
    """A conta da tabela: a mesma em todo caminho (a substituição é municipal, como a emissão)."""
    contagem: dict[str, int] = {}
    for celula in CELULAS_V2 + CELULAS_V1:
        tipo, trecho = esperado(*celula)
        chave = tipo if tipo == "municipal" else f"recusa:{trecho or 'rota nacional'}"
        contagem[chave] = contagem.get(chave, 0) + 1
    # No /v2 (45 células): 10 saem pelo município, 26 são recusadas porque o `opSimpNac` diverge do regime que o cadastro
    # sabe para a data (8 delas com a mesma rota: E0160) e 9 porque o `opSimpNac` leva à rota nacional. Na v1 (15): 7
    # pelo município, 6 recusadas pela rota nacional do cadastro e 2 sem regime na data.
    assert contagem == {
        "municipal": 17,
        "recusa:regime do cadastro": 26,
        "recusa:opSimpNac": 9,
        "recusa:regime_inicio": 2,
        "recusa:rota nacional": 6,
    }


# ------------------------------------------------------------------------------------- fixtures e caminhos


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()
    assert rede_sem_trava.avisos == {}


@pytest.fixture
def transporte(app_teste):
    duble = TransporteMunicipal(
        GerarNfse=gerar_ok(),
        ConsultarNfsePorRps=consulta_sem_nota(),
        CancelarNfse=cancelamento_ok(),
        RecepcionarLoteRps=recepcao_ok(),
        SubstituirNfse=substituicao_ok(),
    )
    app_teste.dependency_overrides[emissoes.obter_transporte_municipal] = lambda: duble
    return duble


@pytest.fixture
def sem_nacional(monkeypatch):
    """Nenhum pedido daqui chega ao emissor nacional: o dublê da SEFIN falha o teste se for chamado."""

    def proibido(self, *_args, **_kwargs):
        raise AssertionError("a NFS-e municipal chamou o emissor nacional")

    for metodo in ("emitir", "consultar_dps", "consultar_nfse", "registrar_evento"):
        monkeypatch.setattr(SefinMockAdapter, metodo, proibido)


@pytest.fixture
async def quem(cliente, sessao_db, transporte, sem_nacional):
    dados = await tenant_com_escopo(cliente)
    tenant = {**dados["tenant"], "api_key": dados["cabecalho"]["X-API-Key"]}
    await configurar_municipal(cliente, sessao_db, tenant)
    await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)
    await registrar_municipio(sessao_db)
    return tenant


def _transmitidas(transporte) -> list[str]:
    return [op for op in transporte.operacoes() if op in TRANSMITE]


def _optante(transporte, operacao: Operacao) -> list[str]:
    envio = transporte.envios[-1]
    return [
        e.text for e in dados_do_envio(envio["corpo"], operacao).iter(f"{N}OptanteSimplesNacional")
    ]


def _pedido_v2(op: str, competencia: date) -> dict[str, Any]:
    return corpo(
        emitente__regTrib={"opSimpNac": op, "regEspTrib": "0"},
        documento__dCompet=competencia.isoformat(),
    )


async def _v1_emitir(cliente, quem, chave: str, competencia: date):
    return await cliente.post(
        "/v1/emissoes",
        json={
            "valor": "1500.00",
            "descricao": "Suporte",
            "data_competencia": competencia.isoformat(),
        },
        headers={"X-API-Key": quem["api_key"], "Idempotency-Key": chave},
    )


async def _conferir(resposta, transporte, celula, operacao: Operacao, antes: int) -> None:
    tipo, trecho = esperado(*celula)
    if tipo == "recusa":
        assert resposta.status_code == 422, (celula, resposta.text)
        assert trecho in resposta.text, (celula, resposta.text)
        assert len(_transmitidas(transporte)) == antes, (celula, transporte.operacoes())
        return
    assert resposta.status_code in (200, 201), (celula, resposta.text)
    assert len(_transmitidas(transporte)) == antes + 1, (celula, transporte.operacoes())
    assert set(_optante(transporte, operacao)) == {trecho}, celula


@pytest.mark.parametrize(("pedido", "cadastro", "competencia"), CELULAS_V2)
async def test_unitaria_v2(cliente, quem, transporte, sessao_db, pedido, cadastro, competencia):
    await _cadastrar(sessao_db, cadastro)
    resposta = await emitir(cliente, quem, _pedido_v2(pedido, _competencia(competencia)))
    await _conferir(resposta, transporte, (pedido, cadastro, competencia), Operacao.GERAR_NFSE, 0)
    if esperado(pedido, cadastro, competencia)[0] == "recusa":
        assert await contar(Invoice) == 0
        assert await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps)) == 1


@pytest.mark.parametrize(("pedido", "cadastro", "competencia"), CELULAS_V2)
async def test_lote_v2(cliente, quem, transporte, sessao_db, pedido, cadastro, competencia):
    await _cadastrar(sessao_db, cadastro)
    pedido_lote = lote(_pedido_v2(pedido, _competencia(competencia)))
    resposta = await emitir(cliente, quem, pedido_lote, LOTES)
    await _conferir(
        resposta, transporte, (pedido, cadastro, competencia), Operacao.RECEPCIONAR_LOTE_RPS, 0
    )


@pytest.mark.parametrize(("pedido", "cadastro", "competencia"), CELULAS_V2)
async def test_substituicao_v2(cliente, quem, transporte, sessao_db, pedido, cadastro, competencia):
    data = _competencia(competencia)
    await _cadastrar(sessao_db, "normal")
    original = await emitir(cliente, quem, _pedido_v2("1", data))
    assert original.status_code == 201, original.text
    await _cadastrar(sessao_db, cadastro)
    nova = substituta(
        emitente__regTrib={"opSimpNac": pedido, "regEspTrib": "0"},
        documento__dCompet=data.isoformat(),
    )
    resposta = await cliente.post(
        f"{BASE}/{original.json()['referencia']}/substituicao",
        json=nova,
        headers=_cabecalho(quem, nova["referencia"]),
    )
    await _conferir(
        resposta, transporte, (pedido, cadastro, competencia), Operacao.SUBSTITUIR_NFSE, 1
    )


@pytest.mark.parametrize(("pedido", "cadastro", "competencia"), CELULAS_V1)
async def test_unitaria_v1(cliente, quem, transporte, sessao_db, pedido, cadastro, competencia):
    await _cadastrar(sessao_db, cadastro)
    resposta = await _v1_emitir(cliente, quem, "v1-regime", _competencia(competencia))
    await _conferir(resposta, transporte, (pedido, cadastro, competencia), Operacao.GERAR_NFSE, 0)
    assert await contar(FiscalDocument) == (1 if resposta.status_code == 201 else 0)


@pytest.mark.parametrize(("pedido", "cadastro", "competencia"), CELULAS_V1)
async def test_lote_v1(cliente, quem, transporte, sessao_db, pedido, cadastro, competencia):
    await _cadastrar(sessao_db, cadastro)
    resposta = await cliente.post(
        "/v1/nfse/lotes-rps",
        json={
            "itens": [
                {
                    "valor": "10.00",
                    "descricao": "Serviço",
                    "data_competencia": _competencia(competencia).isoformat(),
                }
            ]
        },
        headers={"X-API-Key": quem["api_key"], "Idempotency-Key": "lote-v1-regime"},
    )
    await _conferir(
        resposta, transporte, (pedido, cadastro, competencia), Operacao.RECEPCIONAR_LOTE_RPS, 0
    )


@pytest.mark.parametrize(("pedido", "cadastro", "competencia"), CELULAS_V1)
async def test_substituicao_v1(cliente, quem, transporte, sessao_db, pedido, cadastro, competencia):
    data = _competencia(competencia)
    await _cadastrar(sessao_db, "normal")
    original = await _v1_emitir(cliente, quem, "v1-original", data)
    assert original.status_code == 201, original.text
    await _cadastrar(sessao_db, cadastro)
    resposta = await cliente.post(
        f"/v1/emissoes/{original.json()['invoice_id']}/substituicao",
        json={
            "valor": "1800.00",
            "descricao": "Serviço refeito",
            "codigo_cancelamento": "1",
            "data_competencia": data.isoformat(),
        },
        headers={"X-API-Key": quem["api_key"], "Idempotency-Key": "v1-subst"},
    )
    await _conferir(
        resposta, transporte, (pedido, cadastro, competencia), Operacao.SUBSTITUIR_NFSE, 1
    )


# ------------------------------------------------------------------------------------- as sondas da revisão


@pytest.mark.parametrize("regime", [{"optante_mei": True}, {"simples_nacional": True}])
async def test_critico_pedido_municipal_nao_sai_como_nfse_nacional(
    cliente, transporte, sessao_db, sem_nacional, regime
) -> None:
    """Configuração com os campos da nacional, cadastro que leva à nacional e pedido `opSimpNac` 1: 422, nada sai."""
    dados = await tenant_com_escopo(cliente)
    tenant = {**dados["tenant"], "api_key": dados["cabecalho"]["X-API-Key"]}
    await configurar_municipal(
        cliente, sessao_db, tenant, codigo=FORTALEZA, extra={"incentivo_fiscal": False}
    )
    await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)
    await registrar_municipio(sessao_db, codigo=FORTALEZA)
    await sessao_db.execute(
        update(TenantFiscalConfig).values(
            codigo_tributacao_nacional="171901",
            serie_dps="1",
            extra={"incentivo_fiscal": False, "p_tot_trib_sn": "6.00", "reg_ap_trib_sn": "1"},
            **regime,
        )
    )
    await sessao_db.commit()

    resposta = await emitir(cliente, tenant, corpo(documento__cLocEmi=FORTALEZA))

    assert resposta.status_code == 422, resposta.text
    assert (
        resposta.json()["codigo"] == "PEDIDO_INVALIDO" and "opSimpNac" in resposta.json()["detail"]
    )
    assert transporte.operacoes() == []
    assert await contar(FiscalDocument) == 0 and await contar(Invoice) == 0
    assert await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps)) == 1


async def test_critico_servico_recusa_a_divergencia_sem_a_conferencia_do_contrato(
    cliente, quem, transporte, sessao_db, monkeypatch
) -> None:
    """A decisão de `servico.emitir` é a mesma da conferência: sem ela, a divergência é recusada no serviço."""

    async def sem_conferencia(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(rotas_municipais, "conferir_municipio", sem_conferencia)
    await _cadastrar(sessao_db, "me_epp")

    resposta = await emitir(cliente, quem, _pedido_v2("1", hoje_em_brasilia()))

    assert resposta.status_code == 422, resposta.text
    assert "opSimpNac" in resposta.text
    assert transporte.operacoes() == [] and await contar(FiscalDocument) == 0


async def test_critico_rota_nacional_nunca_alcancada_a_partir_do_v2_municipal(
    cliente, quem, transporte, sessao_db, monkeypatch
) -> None:
    """Segunda trava: mesmo com a decisão errada (nacional), o pedido do `/v2/nfse-municipal` não vira DPS."""

    async def sem_conferencia(*_args, **_kwargs) -> None:
        return None

    nacional = DecisaoRota(
        rota="nacional", permitido=True, motivo="forçada no teste", confirmado=True
    )
    monkeypatch.setattr(rotas_municipais, "conferir_municipio", sem_conferencia)
    monkeypatch.setattr(
        servico,
        "decidir_rota_da_emissao",
        lambda *_a, **_k: servico.RotaDaEmissao(Regime(False, False), nacional),
    )

    resposta = await emitir(cliente, quem, _pedido_v2("1", hoje_em_brasilia()))

    assert resposta.status_code == 422, resposta.text
    assert "só sai pelo município" in resposta.text
    assert transporte.operacoes() == [] and await contar(FiscalDocument) == 0


async def test_alto_1_lote_me_epp_com_itens_nao_optantes_e_recusado(
    cliente, quem, transporte, sessao_db
) -> None:
    await _cadastrar(sessao_db, "me_epp")
    pedido = lote(_pedido_v2("1", hoje_em_brasilia()), _pedido_v2("1", hoje_em_brasilia()))
    resposta = await emitir(cliente, quem, pedido | {"sincrono": True}, LOTES)
    assert resposta.status_code == 422, resposta.text
    assert "opSimpNac" in resposta.text
    assert _transmitidas(transporte) == []


async def test_alto_2_unitaria_de_mes_anterior_com_o_regime_no_pedido_e_cadastro_sem_inicio(
    cliente, quem, transporte, sessao_db
) -> None:
    """O regime declarado vale quando o cadastro não diz o da data; a unitária e o lote decidem igual."""
    await _cadastrar(sessao_db, "sem_inicio")
    data = _competencia("anterior")

    unitaria = await emitir(cliente, quem, _pedido_v2("1", data))
    assert unitaria.status_code == 201, unitaria.text
    assert unitaria.json()["estado"] == "autorizado"

    pelo_lote = await emitir(cliente, quem, lote(_pedido_v2("1", data)), LOTES)
    assert pelo_lote.status_code == 201, pelo_lote.text


async def test_cadastro_sem_regime_inicio_recusa_a_v1_de_mes_anterior(
    cliente, quem, transporte, sessao_db
) -> None:
    """Sem o regime no pedido, a data que o cadastro não cobre é recusada, com a orientação (`regime_inicio`)."""
    await _cadastrar(sessao_db, "sem_inicio")
    resposta = await _v1_emitir(cliente, quem, "v1-sem-inicio", _competencia("anterior"))
    assert resposta.status_code == 422, resposta.text
    assert "regime_inicio" in resposta.text
    assert transporte.operacoes() == []


# ------------------------------------------------------------------------------------- baixos da revisão


async def test_prova_municipal_com_xml_ilegivel_fica_incerta_e_nao_500(
    cliente, quem, transporte, sessao_db
) -> None:
    emitida = await emitir(cliente, quem, _pedido_v2("1", hoje_em_brasilia()))
    assert emitida.status_code == 201, emitida.text
    await sessao_db.execute(update(FiscalDocument).values(xml_autorizado="isto não é XML"))
    await sessao_db.commit()

    lido = await cliente.get(f"{BASE}/{emitida.json()['referencia']}", headers=_cabecalho(quem))

    assert lido.status_code == 200, lido.text
    assert lido.json()["estado"] == "situacao_incerta"
    assert lido.json()["prova"] == {
        "numero": None,
        "codigo_verificacao": None,
        "data_emissao": None,
    }


async def test_recusa_da_rota_municipal_no_envio_tem_o_codigo_do_contrato(
    cliente, quem, transporte, sessao_db, monkeypatch
) -> None:
    """`ErroRotaMunicipal` que só aparece no envio (o registro mudou depois da conferência) sai com o código do
    contrato, e não como 500."""
    from app.nfse import emissao_municipal
    from app.nfse.abrasf204.roteamento import CodigoRotaMunicipal, ErroRotaMunicipal

    async def sem_registro(*_args, **_kwargs):
        raise ErroRotaMunicipal(
            CodigoRotaMunicipal.MUNICIPIO_SEM_REGISTRO,
            "o município saiu do registro",
            pendencia="registrar o município",
        )

    monkeypatch.setattr(emissao_municipal, "resolver", sem_registro)

    resposta = await emitir(cliente, quem, _pedido_v2("1", hoje_em_brasilia()))

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "MUNICIPIO_SEM_DRIVER"
    assert transporte.operacoes() == [] and await contar(Invoice) == 0


async def test_substituicao_v2_confere_o_regime_antes_da_cota(
    cliente, quem, transporte, sessao_db, monkeypatch
) -> None:
    """A divergência na substituição do /v2 é recusada pela conferência do município, antes de gastar cota."""
    data = _competencia("corrente")
    await _cadastrar(sessao_db, "normal")
    original = await emitir(cliente, quem, _pedido_v2("1", data))
    assert original.status_code == 201, original.text
    cotas: list[object] = []

    async def contar_cota(cota, tenant) -> None:
        cotas.append(tenant)

    monkeypatch.setattr(rotas_municipais, "verificar_cota", contar_cota)
    nova = substituta(
        emitente__regTrib={"opSimpNac": "3", "regEspTrib": "0"}, documento__dCompet=data.isoformat()
    )

    resposta = await cliente.post(
        f"{BASE}/{original.json()['referencia']}/substituicao",
        json=nova,
        headers=_cabecalho(quem, nova["referencia"]),
    )

    assert resposta.status_code == 422, resposta.text
    assert "regime do cadastro" in resposta.text
    assert cotas == [] and "SubstituirNfse" not in transporte.operacoes()


async def test_lote_v2_diz_qual_documento_causou_a_recusa(
    cliente, quem, transporte, sessao_db
) -> None:
    await _cadastrar(sessao_db, "normal")
    hoje = hoje_em_brasilia()
    pedido = lote(_pedido_v2("1", hoje), _pedido_v2("3", hoje))
    segundo = pedido["documentos"][1]["referencia"]

    resposta = await emitir(cliente, quem, pedido, LOTES)

    assert resposta.status_code == 422, resposta.text
    corpo_erro = resposta.json()
    assert corpo_erro["detail"].startswith(f"documento 2 (referência {segundo}): ")
    assert corpo_erro["detalhes"][0] == {
        "campo": "emitente.regTrib.opSimpNac",
        "recebido": "3",
        "documento": 2,
        "referencia": segundo,
    }
    assert _transmitidas(transporte) == []


async def test_substituicao_v1_depois_da_adesao_do_municipio_e_recusada(
    cliente, quem, transporte, sessao_db
) -> None:
    """O cadastro não tem a data da adesão: depois dela, a substituição pela v1 sai pela rota nacional, e a substituição
    municipal é recusada sem enviar (`docs/NFSE-MUNICIPAL-ABRASF.md`). A nota antiga pode ser cancelada no município."""
    await _cadastrar(sessao_db, "normal")
    original = await _v1_emitir(cliente, quem, "v1-antes-da-adesao", ANTES_DA_OBRIGACAO)
    assert original.status_code == 201, original.text
    await sessao_db.execute(update(TenantFiscalConfig).values(aderente_emissor_nacional=True))
    await sessao_db.commit()

    resposta = await cliente.post(
        f"/v1/emissoes/{original.json()['invoice_id']}/substituicao",
        json={
            "valor": "1800.00",
            "descricao": "Serviço refeito",
            "codigo_cancelamento": "1",
            "data_competencia": ANTES_DA_OBRIGACAO.isoformat(),
        },
        headers={"X-API-Key": quem["api_key"], "Idempotency-Key": "v1-depois-da-adesao"},
    )

    assert resposta.status_code == 422, resposta.text
    assert "rota nacional" in resposta.text and "aderente" in resposta.text
    assert "SubstituirNfse" not in transporte.operacoes()
