"""Rotas do Integra Contador (ADR 0042) contra o simulador em processo e PostgreSQL real.

O que se prova:

- credencial só de escrita: selada no cofre, nunca devolvida nem ecoada em erro ou trilha;
- sem credencial, sem simulação permitida ou sem produção habilitada, a recusa vem antes de qualquer chamada;
- declarar exige confirmação e `Idempotency-Key`; a conferência pela prévia do Simples vai como
  `valoresParaComparacao`; a mesma chave não transmite duas vezes; tipo original x retificadora conferido;
- resposta perdida deixa a operação `indeterminada`: repetir a chave não reenvia, outra chave no mesmo período é
  recusada, e só a reconciliação (consulta) decide — concluída com prova, ou não enviada e então reenviável;
- a resposta atrasada não sobrescreve o que a reconciliação já decidiu;
- em produção, transmissão desligada por padrão; o transporte real exige o e-CNPJ do contratante;
- DAS mensal, cobrança, processo e avulso, consultas e cálculo sem transmissão.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from decimal import Decimal
from typing import Any

import httpx
import pytest
from app.api.v1 import integra_contador as rotas
from app.api.v1.integra_contador import DeclaracaoIn
from app.contrato_v2.pedido import hash_canonico
from app.core.catalogo_erros import CodigoErro
from app.core.config import Settings, get_settings
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.integra_contador import CredencialIntegraContador, OperacaoIntegraContador
from app.db.models.tenant import Tenant
from app.integra_contador import servico as integra
from app.integra_contador.cliente import Credencial, RecusaDefinitiva
from app.integra_contador.simulador import SimuladorIntegraContador
from app.integra_contador.simulador_base import PDF_SIMULADO
from sqlalchemy import select, update

from tests.test_fase2_certificado import SENHA, gerar_pfx

CONTRATANTE = "11222333000181"
CONTRIBUINTE = "11444777000161"
CHAVE = "chave-de-teste-nao-secreta"
SEGREDO = "segredo-de-teste-nao-secreto"
CHAVE_ADMIN = "admin-integra-contador-0123456789"
PA = "202610"


@pytest.fixture
def configuracao(app_teste) -> dict[str, Any]:
    """Settings do teste com admin ligado; `transmissao` liga a chave da transmissão em produção."""
    estado: dict[str, Any] = {"transmissao": False, "simulacao": True}

    def settings() -> Settings:
        return Settings(
            environment="test",
            admin_habilitado=True,
            admin_api_key=CHAVE_ADMIN,
            simulacao_fiscal_habilitada=estado["simulacao"],
            integra_contador_transmissao_habilitada=estado["transmissao"],
        )

    app_teste.dependency_overrides[get_settings] = settings
    yield estado
    app_teste.dependency_overrides.clear()


async def _tenant(cliente, escopos: list[str] | None = None) -> dict[str, str]:
    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"ic-{uuid.uuid4().hex[:8]}", "nome": "Contabilidade"}
    )
    assert criado.status_code == 201, criado.text
    tenant = criado.json()
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave",
        json={"escopos": escopos or ["leitura", "emissao"]},
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert rotacao.status_code == 200, rotacao.text
    return {"id": tenant["id"], "X-API-Key": rotacao.json()["api_key"]}


def _cab(tenant: dict[str, str], **extra: str) -> dict[str, str]:
    return {"X-API-Key": tenant["X-API-Key"], **extra}


async def _configurar(cliente, tenant: dict[str, str], contratante: str = CONTRATANTE) -> None:
    resposta = await cliente.put(
        "/v1/me/integra-contador/credencial",
        json={"contratante_cnpj": contratante, "consumer_key": CHAVE, "consumer_secret": SEGREDO},
        headers=_cab(tenant),
    )
    assert resposta.status_code == 200, resposta.text


def _simulador(tenant: dict[str, str], contratante: str = CONTRATANTE) -> SimuladorIntegraContador:
    return integra.simulador_do_tenant(
        uuid.UUID(tenant["id"]), Credencial(contratante, CHAVE, SEGREDO)
    )


def _envios(simulador: SimuladorIntegraContador, id_servico: str) -> int:
    return sum(1 for _, servico in simulador.chamadas if servico == id_servico)


def _declaracao(
    *,
    tipo: str = "original",
    pa: str = PA,
    conferencia: dict[str, Any] | None = None,
    confirmar: bool = True,
    ambiente: str = "simulacao",
    **campos: Any,
) -> dict[str, Any]:
    corpo: dict[str, Any] = {
        "ambiente": ambiente,
        "contribuinte": CONTRIBUINTE,
        "periodo_apuracao": pa,
        "tipo": tipo,
        "declaracao": {
            "receitaPaCompetenciaInterno": "1000.00",
            "receitaPaCompetenciaExterno": "0.00",
            "estabelecimentos": [
                {
                    "cnpjCompleto": CONTRIBUINTE,
                    "atividades": [
                        {
                            "idAtividade": 1,
                            "valorAtividade": "1000.00",
                            "receitasAtividade": [{"valor": "1000.00"}],
                        }
                    ],
                }
            ],
            **campos,
        },
        "conferencia": conferencia
        or {"previa": {"sublimite_excedido": False, "rbt12": "100000.00", "anexos": {"1": "I"}}},
    }
    if confirmar:
        corpo["confirmacao"] = {"contribuinte": CONTRIBUINTE, "periodo_apuracao": pa}
    return corpo


async def _declarar(cliente, tenant, chave: str, corpo: dict[str, Any] | None = None):
    return await cliente.post(
        "/v1/integra-contador/pgdasd/declaracoes",
        json=corpo or _declaracao(),
        headers=_cab(tenant, **{"Idempotency-Key": chave}),
    )


async def _das(cliente, tenant, chave: str, **corpo: Any):
    return await cliente.post(
        "/v1/integra-contador/pgdasd/das",
        json={"ambiente": "simulacao", "contribuinte": CONTRIBUINTE, **corpo},
        headers=_cab(tenant, **{"Idempotency-Key": chave}),
    )


async def _consultar(cliente, tenant, caminho: str, **query: str):
    return await cliente.get(
        f"/v1/integra-contador/pgdasd/{caminho}",
        params={"ambiente": "simulacao", "contribuinte": CONTRIBUINTE, **query},
        headers=_cab(tenant),
    )


#: Prévia do motor para Anexo I, 1ª faixa, receita de R$ 1.000,00 (4% = R$ 40,00 repartidos).
VALORES_DA_PREVIA = [
    {"codigoTributo": 1001, "valor": "2.20"},
    {"codigoTributo": 1002, "valor": "1.40"},
    {"codigoTributo": 1004, "valor": "5.10"},
    {"codigoTributo": 1005, "valor": "1.10"},
    {"codigoTributo": 1006, "valor": "16.60"},
    {"codigoTributo": 1007, "valor": "13.60"},
]


# -- credencial -----------------------------------------------------------------------------------------------


async def test_credencial_so_de_escrita_selada_e_fora_da_trilha(
    cliente, configuracao, sessao_db
) -> None:
    tenant = await _tenant(cliente)
    url = "/v1/me/integra-contador/credencial"
    assert (await cliente.get(url, headers=_cab(tenant))).json() == {
        "configurada": False,
        "contratante_cnpj": None,
        "atualizada_em": None,
    }
    invalida = await cliente.put(
        url,
        json={
            "contratante_cnpj": "11222333000180",
            "consumer_key": CHAVE,
            "consumer_secret": SEGREDO,
        },
        headers=_cab(tenant),
    )
    assert invalida.status_code == 422
    assert CHAVE not in invalida.text and SEGREDO not in invalida.text

    await _configurar(cliente, tenant)
    await _configurar(cliente, tenant)  # troca: continua uma linha
    lida = await cliente.get(url, headers=_cab(tenant))
    assert lida.json()["configurada"] is True
    assert lida.json()["contratante_cnpj"] == CONTRATANTE
    assert CHAVE not in lida.text and SEGREDO not in lida.text

    linhas = (await sessao_db.scalars(select(CredencialIntegraContador))).all()
    assert len(linhas) == 1
    assert CHAVE.encode() not in linhas[0].credencial_selada
    assert SEGREDO.encode() not in linhas[0].credencial_selada
    assert CHAVE not in repr(linhas[0])
    trilha = (await sessao_db.scalars(select(AuditoriaEvento))).all()
    assert any(e.acao == "integra_contador.credencial.gravar" for e in trilha)
    assert all(CHAVE not in json.dumps(e.detalhe or {}) for e in trilha)

    for _ in range(2):
        apagada = await cliente.delete(url, headers=_cab(tenant))
        assert apagada.status_code == 204
    assert (await cliente.get(url, headers=_cab(tenant))).json()["configurada"] is False


async def test_credencial_de_outro_tenant_nao_abre(cliente, configuracao, sessao_db) -> None:
    """AAD = tenant + contratante: o blob copiado para outro tenant não abre."""
    a, b = await _tenant(cliente), await _tenant(cliente)
    await _configurar(cliente, a)
    await _configurar(cliente, b)
    linha_a = await sessao_db.scalar(
        select(CredencialIntegraContador).where(
            CredencialIntegraContador.tenant_id == uuid.UUID(a["id"])
        )
    )
    linha_b = await sessao_db.scalar(
        select(CredencialIntegraContador).where(
            CredencialIntegraContador.tenant_id == uuid.UUID(b["id"])
        )
    )
    linha_b.credencial_selada = linha_a.credencial_selada
    await sessao_db.commit()
    resposta = await _consultar(cliente, b, "declaracoes", periodo_apuracao=PA)
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "INTEGRA_CONTADOR_CREDENCIAL_ILEGIVEL"
    assert "PUT /v1/me/integra-contador/credencial" in resposta.json()["proxima_acao"]
    assert _simulador(b).chamadas == []


# -- portões antes de qualquer chamada -----------------------------------------------------------------------


async def test_sem_credencial_recusa_antes_de_chamar(cliente, configuracao) -> None:
    tenant = await _tenant(cliente)
    resposta = await _consultar(cliente, tenant, "declaracoes", periodo_apuracao=PA)
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"


async def test_simulacao_desligada_recusa(cliente, configuracao) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    configuracao["simulacao"] = False
    resposta = await _consultar(cliente, tenant, "declaracoes", periodo_apuracao=PA)
    assert resposta.json()["codigo"] == "SIMULACAO_FISCAL_DESABILITADA"


async def test_producao_sem_habilitacao_recusa_antes_de_abrir_transporte(
    cliente, configuracao, app_teste
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    aberturas: list[str] = []

    async def fabrica(*_: Any) -> httpx.AsyncBaseTransport:
        aberturas.append("abriu")
        raise AssertionError("não devia abrir")

    app_teste.dependency_overrides[rotas.obter_fabrica_transporte] = lambda: fabrica
    resposta = await cliente.get(
        "/v1/integra-contador/pgdasd/declaracoes",
        params={"ambiente": "producao", "contribuinte": CONTRIBUINTE, "ano_calendario": "2026"},
        headers=_cab(tenant),
    )
    assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    assert aberturas == []


async def test_producao_habilitada_usa_a_fabrica_e_transmissao_fica_desligada(
    cliente, configuracao, app_teste
) -> None:
    tenant = await _tenant(cliente, ["leitura", "emissao", "producao"])
    await _configurar(cliente, tenant)
    habilitado = await cliente.put(
        f"/v1/admin/tenants/{tenant['id']}/producao",
        json={"modelos": ["integra-contador"]},
        headers={"X-Admin-Key": CHAVE_ADMIN},
    )
    assert habilitado.status_code == 200, habilitado.text
    real = SimuladorIntegraContador(
        consumer_key=CHAVE,
        consumer_secret=SEGREDO,
        contratante=CONTRATANTE,
        procuracao_universal=True,
    )

    async def fabrica(_db, _tenant, credencial, _settings) -> httpx.AsyncBaseTransport:
        assert credencial.consumer_key == CHAVE  # veio do cofre
        return real.transporte()

    app_teste.dependency_overrides[rotas.obter_fabrica_transporte] = lambda: fabrica
    corpo = _declaracao(ambiente="producao")
    desligada = await _declarar(cliente, tenant, "p-1", corpo)
    assert desligada.status_code == 403
    assert desligada.json()["codigo"] == "INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA"
    assert real.chamadas == []

    configuracao["transmissao"] = True
    sem_limite = await _declarar(cliente, tenant, "p-1", corpo)
    assert (
        sem_limite.status_code == 403
    )  # D37: produção sem teto e orçamento do dono não chama nada
    assert sem_limite.json()["codigo"] == "INTEGRA_CONTADOR_LIMITE_NAO_CONFIGURADO"
    assert real.chamadas == []
    limites = await cliente.put(
        "/v1/me/integra-contador/limites",
        json={"janela": "mes", "teto_requisicoes": 100, "orcamento_centavos": 10000},
        headers=_cab(tenant),
    )
    assert limites.status_code == 200, limites.text
    ligada = await _declarar(cliente, tenant, "p-1", corpo)
    assert ligada.status_code == 200, ligada.text
    assert ligada.headers["X-Integra-Contador-Consumo"].startswith("requisicoes=")
    assert ligada.json()["ambiente"] == "producao"
    assert _envios(real, "TRANSDECLARACAO11") == 1


async def test_transporte_real_exige_o_e_cnpj_do_contratante(
    cliente, configuracao, sessao_db, cliente_real_com_rede_trocada
) -> None:
    tenant = await _tenant(cliente)
    linha = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
    settings = Settings(environment="test")
    credencial = Credencial(CONTRATANTE, CHAVE, SEGREDO)
    with pytest.raises(Exception, match="certificado") as sem:
        await integra.transporte_real(sessao_db, linha, credencial, settings)
    assert getattr(sem.value, "codigo", None).value == "CERTIFICADO_AUSENTE"

    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("a1.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=_cab(tenant),
    )
    assert enviado.status_code == 201, enviado.text
    transporte = await integra.transporte_real(sessao_db, linha, credencial, settings)
    assert isinstance(transporte, httpx.AsyncHTTPTransport)  # montado, nenhuma conexão aberta
    with pytest.raises(Exception) as outro:
        await integra.transporte_real(
            sessao_db, linha, Credencial("11444777000161", CHAVE, SEGREDO), settings
        )
    assert outro.value.codigo.value == "INTEGRA_CONTADOR_CONTRATANTE_DIVERGENTE"


# -- declaração -------------------------------------------------------------------------------------------------


async def test_declarar_com_previa_e_idempotente_e_guarda_a_prova(
    cliente, configuracao, sessao_db
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    resposta = await _declarar(cliente, tenant, "d-1")
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["situacao"] == "concluida"
    assert corpo["numero_declaracao"] == f"{CONTRIBUINTE[:8]}{PA}001"
    assert corpo["confirmado_em"] is not None
    assert corpo["prova"]["sha256"] == hashlib.sha256(corpo["prova"]["corpo"].encode()).hexdigest()
    enviado = json.loads(json.loads(corpo["prova"]["corpo"])["pedidoDados"]["dados"])
    assert enviado["indicadorComparacao"] is True
    assert enviado["declaracao"]["tipoDeclaracao"] == 1
    assert [
        {"codigoTributo": v["codigoTributo"], "valor": f"{Decimal(str(v['valor'])):.2f}"}
        for v in enviado["valoresParaComparacao"]
    ] == VALORES_DA_PREVIA

    simulador = _simulador(tenant)
    repetida = await _declarar(cliente, tenant, "d-1")
    assert repetida.json()["operacao_id"] == corpo["operacao_id"]
    assert _envios(simulador, "TRANSDECLARACAO11") == 1

    outro_corpo = await _declarar(cliente, tenant, "d-1", _declaracao(tipo="retificadora"))
    assert outro_corpo.status_code == 409
    assert outro_corpo.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"

    lida = await cliente.get(
        f"/v1/integra-contador/operacoes/{corpo['operacao_id']}", headers=_cab(tenant)
    )
    assert lida.json()["dados"]["idDeclaracao"] == corpo["numero_declaracao"]
    linha = await sessao_db.get(OperacaoIntegraContador, uuid.UUID(corpo["operacao_id"]))
    assert linha.confirmado_por and linha.antes == {"declaracoes": [], "das": []}


async def test_tipo_da_declaracao_e_conferido_antes_de_enviar(cliente, configuracao) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    retificar_sem_original = await _declarar(
        cliente, tenant, "t-1", _declaracao(tipo="retificadora")
    )
    assert retificar_sem_original.status_code == 409
    assert retificar_sem_original.json()["tipo_esperado"] == "original"
    # A recusa local ficou gravada: repetir a chave devolve a mesma recusa, sem chamar.
    simulador = _simulador(tenant)
    de_novo = await _declarar(cliente, tenant, "t-1", _declaracao(tipo="retificadora"))
    assert de_novo.json()["codigo"] == "INTEGRA_CONTADOR_TIPO_DECLARACAO_DIVERGENTE"

    assert (await _declarar(cliente, tenant, "t-2")).status_code == 200
    original_de_novo = await _declarar(cliente, tenant, "t-3")
    assert original_de_novo.json()["tipo_esperado"] == "retificadora"
    retificadora = await _declarar(cliente, tenant, "t-4", _declaracao(tipo="retificadora"))
    assert retificadora.status_code == 200, retificadora.text
    assert retificadora.json()["numero_declaracao"].endswith("002")
    assert _envios(simulador, "TRANSDECLARACAO11") == 2


@pytest.mark.parametrize(
    "confirmacao",
    [
        None,
        {"contribuinte": "11222333000181", "periodo_apuracao": PA},
        {"contribuinte": CONTRIBUINTE, "periodo_apuracao": "202609"},
    ],
)
async def test_sem_confirmacao_do_proprio_pedido_nada_sai(
    cliente, configuracao, confirmacao
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    corpo = _declaracao(confirmar=False)
    if confirmacao is not None:
        corpo["confirmacao"] = confirmacao
    resposta = await _declarar(cliente, tenant, "c-1", corpo)
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE"
    assert _simulador(tenant).chamadas == []


@pytest.mark.parametrize(
    ("ajuste", "codigo", "motivo"),
    [
        (
            {"receitaPaCompetenciaExterno": "10.00"},
            "INTEGRA_CONTADOR_CONFERENCIA_NAO_SUPORTADA",
            "RECEITA_EXTERNA",
        ),
        ({"valorFixoIcms": "10.00"}, "INTEGRA_CONTADOR_CONFERENCIA_NAO_SUPORTADA", "VALOR_FIXO"),
        (
            {"receitaPaCaixaInterno": "1.00"},
            "INTEGRA_CONTADOR_CONFERENCIA_NAO_SUPORTADA",
            "REGIME_DE_CAIXA",
        ),
        (
            {"naoOptante": {"esferaAdm": "1", "uf": "GO", "codMunicipio": "9373", "processo": "1"}},
            "INTEGRA_CONTADOR_CONFERENCIA_NAO_SUPORTADA",
            "NAO_OPTANTE",
        ),
    ],
)
async def test_conferencia_pela_previa_recusa_o_que_nao_cobre(
    cliente, configuracao, ajuste, codigo, motivo
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    resposta = await _declarar(cliente, tenant, "f-1", _declaracao(**ajuste))
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == codigo
    assert resposta.json()["motivo"] == motivo
    assert _simulador(tenant).chamadas == []


@pytest.mark.parametrize(
    "conferencia",
    [
        {},
        {
            "previa": {"sublimite_excedido": False, "rbt12": "1000.00", "anexos": {"1": "I"}},
            "valores": [{"codigoTributo": 1001, "valor": "1.00"}],
        },
    ],
)
async def test_conferencia_exige_uma_origem(cliente, configuracao, conferencia) -> None:
    tenant = await _tenant(cliente)
    corpo = _declaracao()
    corpo["conferencia"] = conferencia
    assert (await _declarar(cliente, tenant, "u-1", corpo)).status_code == 422


async def test_conferencia_de_2027_recusa_cbs_e_ibs_sem_codigo_e_erro_do_motor(
    cliente, configuracao
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    # 02/2027: a CBS e o IBS ainda não incidem, e a conferência fecha com PIS e Cofins.
    corpo = _declaracao(pa="202702", folhasSalario=[{"pa": 202701, "valor": "100.00"}])
    antes = await _declarar(cliente, tenant, "f-1", corpo)
    assert antes.status_code == 200, antes.text
    corpo = _declaracao(pa="202703", folhasSalario=[{"pa": 202702, "valor": "100.00"}])
    cbs = await _declarar(cliente, tenant, "f-2", corpo)
    assert cbs.json()["motivo"] == "TRIBUTO_SEM_CODIGO_NO_PGDASD"
    teto = await _declarar(
        cliente,
        tenant,
        "f-3",
        _declaracao(
            conferencia={
                "previa": {
                    "sublimite_excedido": False,
                    "rbt12": "99000000.00",
                    "anexos": {"1": "I"},
                }
            }
        ),
    )
    assert teto.json()["codigo"] == "SIMPLES_NAO_SUPORTADO"


async def test_atividade_com_substituicao_recusa_a_conferencia_e_nada_sai(
    cliente, configuracao
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    corpo = _declaracao()
    corpo["declaracao"]["receitaPaCompetenciaInterno"] = "1000.00"
    corpo["declaracao"]["estabelecimentos"][0]["atividades"] = [
        {"idAtividade": 1, "valorAtividade": "600.00", "receitasAtividade": [{"valor": "600.00"}]},
        {"idAtividade": 2, "valorAtividade": "400.00", "receitasAtividade": [{"valor": "400.00"}]},
    ]
    corpo["conferencia"] = {
        "previa": {
            "sublimite_excedido": False,
            "rbt12": "100000.00",
            "anexos": {"1": "I", "2": "I"},
        }
    }
    recusa = await _declarar(cliente, tenant, "st-1", corpo)
    assert recusa.status_code == 422
    assert recusa.json()["codigo"] == "SIMPLES_NAO_SUPORTADO"
    assert recusa.json()["motivo"] == "SIMPLES_ST_NAO_SUPORTADA"
    assert _simulador(tenant).chamadas == []


async def test_receitas_mistas_da_atividade_2_transmitem_com_o_valor_de_cada_uma(
    cliente, configuracao
) -> None:
    """RBT12 100.000 (1ª faixa, 4%): 600,00 com ST do ICMS e 400,00 com PIS e Cofins monofásicos.

    IRPJ 5,5% de 4% = 0,22%: 1,32 + 0,88; CSLL 0,14%: 0,84 + 0,56; Cofins 0,5096% só de 600: 3,06; PIS 0,1104% só de
    600: 0,66; CPP 1,66%: 9,96 + 6,64; ICMS 1,36% só de 400: 5,44.
    """
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    corpo = _declaracao(
        conferencia={
            "previa": {"sublimite_excedido": False, "rbt12": "100000.00", "anexos": {"2": "I"}}
        }
    )
    atividade = {
        "idAtividade": 2,
        "valorAtividade": "1000.00",
        "receitasAtividade": [
            {"valor": "600.00", "qualificacoesTributarias": [{"codigoTributo": 1007, "id": 8}]},
            {
                "valor": "400.00",
                "qualificacoesTributarias": [
                    {"codigoTributo": 1004, "id": 9},
                    {"codigoTributo": 1005, "id": 9},
                ],
            },
        ],
    }
    corpo["declaracao"]["estabelecimentos"][0]["atividades"] = [atividade]
    aceita = await _declarar(cliente, tenant, "st-2", corpo)
    assert aceita.status_code == 200, aceita.text
    devidos = aceita.json()["dados"]["valoresDevidos"]
    assert {devido["codigoTributo"]: devido["valor"] for devido in devidos} == {
        1001: 2.20,
        1002: 1.40,
        1004: 3.06,
        1005: 0.66,
        1006: 16.60,
        1007: 5.44,
    }
    # A segunda receita sem qualificação: nada sai.
    del atividade["receitasAtividade"][1]["qualificacoesTributarias"]
    recusa = await _declarar(cliente, tenant, "st-3", corpo)
    assert recusa.status_code == 422
    assert recusa.json()["motivo"] == "SIMPLES_ST_NAO_SUPORTADA"
    assert _envios(simulador, "TRANSDECLARACAO11") == 1


async def test_valores_informados_divergentes_sao_recusa_da_receita_gravada(
    cliente, configuracao
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    simulador.calcular = lambda _: [{"codigoTributo": 1001, "valor": Decimal("1.00")}]
    corpo = _declaracao(conferencia={"valores": [{"codigoTributo": 1001, "valor": "2.00"}]})
    recusa = await _declarar(cliente, tenant, "v-1", corpo)
    assert recusa.status_code == 422
    assert recusa.json()["codigo"] == "INTEGRA_CONTADOR_ENTRADA_INVALIDA"
    assert recusa.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-PGDASD-MSG_ISN_035"
    de_novo = await _declarar(cliente, tenant, "v-1", corpo)
    assert de_novo.json()["mensagens"] == recusa.json()["mensagens"]
    assert _envios(simulador, "TRANSDECLARACAO11") == 1
    assert not simulador.declaracoes


async def test_receita_que_arredonda_a_atividade_inteira_recusa_e_nada_e_transmitido(
    cliente, configuracao
) -> None:
    """Duas receitas de 101,00 (4%). Cofins 0,514696 cada: 0,51 + 0,51 = 1,02 no motor, e 1,029392 -> 1,03 somando antes;
    CPP 1,68 + 1,68 = 3,36 contra 3,35; ICMS 1,37 + 1,37 = 2,74 contra 2,75."""
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    # A Receita simulada soma as receitas da atividade antes de arredondar: 202,00 x 4% x a repartição da 1ª faixa.
    simulador.calcular = lambda _: [
        {"codigoTributo": codigo, "valor": Decimal(valor)}
        for codigo, valor in (
            (1001, "0.44"),
            (1002, "0.28"),
            (1004, "1.03"),
            (1005, "0.22"),
            (1006, "3.35"),
            (1007, "2.75"),
        )
    ]
    corpo = _declaracao(receitaPaCompetenciaInterno="202.00")
    corpo["declaracao"]["estabelecimentos"][0]["atividades"] = [
        {
            "idAtividade": 1,
            "valorAtividade": "202.00",
            "receitasAtividade": [{"valor": "101.00"}, {"valor": "101.00"}],
        }
    ]
    recusa = await _declarar(cliente, tenant, "arred-1", corpo)
    assert recusa.status_code == 422, recusa.text
    mensagem = recusa.json()["mensagens"][0]
    assert mensagem["codigo"] == "EntradaIncorreta-PGDASD-MSG_ISN_035"
    enviados, calculados = mensagem["texto"].split("Valores Calculados")
    assert "1004:1.02" in enviados
    assert "1004:1.03" in calculados
    assert not simulador.declaracoes


@pytest.mark.parametrize(
    ("previa", "motivo"),
    [
        ({}, "SUBLIMITE_NAO_INFORMADO"),
        ({"sublimite_excedido": None}, "SUBLIMITE_NAO_INFORMADO"),
        ({"sublimite_excedido": True}, "SUBLIMITE_EXCEDIDO"),
        ({"sublimite_excedido": False, "rbt12": "3599000.01"}, "SUBLIMITE_EXCEDIDO"),
    ],
)
async def test_conferencia_sem_o_sublimite_resolvido_nao_envia(
    cliente, configuracao, previa, motivo
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    corpo = _declaracao(
        conferencia={"previa": {"rbt12": "100000.00", "anexos": {"1": "I"}, **previa}}
    )
    recusa = await _declarar(cliente, tenant, "sub-1", corpo)
    assert recusa.status_code == 422, recusa.text
    assert recusa.json()["motivo"] == motivo
    assert _simulador(tenant).chamadas == []


async def test_entrega_gravada_antes_do_campo_do_sublimite_responde_pela_mesma_chave(
    cliente, configuracao, sessao_db
) -> None:
    """O reenvio idêntico de uma entrega concluída devolve a operação, embora a conferência de hoje o recusasse."""
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    feita = await _declarar(cliente, tenant, "antiga-1")
    assert feita.status_code == 200, feita.text
    antigo = _declaracao(conferencia={"previa": {"rbt12": "100000.00", "anexos": {"1": "I"}}})
    gravado = DeclaracaoIn.model_validate(antigo).model_dump(mode="json")
    del gravado["conferencia"]["previa"]["sublimite_excedido"]  # como o esquema anterior gravava
    await sessao_db.execute(
        update(OperacaoIntegraContador)
        .where(OperacaoIntegraContador.id == uuid.UUID(feita.json()["operacao_id"]))
        .values(hash_pedido=hash_canonico(gravado))
    )
    await sessao_db.commit()
    repetida = await _declarar(cliente, tenant, "antiga-1", antigo)
    assert repetida.status_code == 200, repetida.text
    assert repetida.json() == feita.json()
    outro = _declaracao(tipo="retificadora", conferencia=antigo["conferencia"])
    assert (await _declarar(cliente, tenant, "antiga-1", outro)).status_code == 409
    assert _envios(_simulador(tenant), "TRANSDECLARACAO11") == 1


# -- resposta perdida -------------------------------------------------------------------------------------------


async def test_resposta_perdida_consulta_e_nunca_declara_de_novo(
    cliente, configuracao, sessao_db
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    simulador.falhar(
        "TRANSDECLARACAO11", 504, depois=True
    )  # a Receita gravou; a resposta se perdeu
    perdida = await _declarar(cliente, tenant, "r-1")
    assert perdida.status_code == 504
    assert perdida.json()["codigo"] == "INTEGRA_CONTADOR_RESULTADO_INDETERMINADO"
    operacao_id = perdida.json()["operacao_id"]

    assert (await _declarar(cliente, tenant, "r-1")).status_code == 504  # a mesma chave não reenvia
    outra_chave = await _declarar(cliente, tenant, "r-2")
    assert outra_chave.status_code == 409
    assert outra_chave.json()["codigo"] == "INTEGRA_CONTADOR_OPERACAO_EM_ABERTO"
    assert outra_chave.json()["operacao_id"] == operacao_id
    assert _envios(simulador, "TRANSDECLARACAO11") == 1

    reconciliada = await cliente.post(
        f"/v1/integra-contador/operacoes/{operacao_id}/reconciliar", headers=_cab(tenant)
    )
    assert reconciliada.status_code == 200, reconciliada.text
    corpo = reconciliada.json()
    assert corpo["situacao"] == "concluida"
    assert corpo["numero_declaracao"] == f"{CONTRIBUINTE[:8]}{PA}001"
    assert corpo["dados"]["recibo"]["nomeArquivo"].startswith("PGDASD-RECIBO-")
    assert _envios(simulador, "TRANSDECLARACAO11") == 1
    assert (await _declarar(cliente, tenant, "r-1")).json()["situacao"] == "concluida"

    # A resposta atrasada da entrega chega depois da reconciliação: não muda o que a consulta decidiu.
    linha_tenant = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
    atrasada = await integra._gravar(
        sessao_db,
        linha_tenant,
        uuid.UUID(operacao_id),
        integra._desfecho(
            "recusada",
            RecusaDefinitiva(CodigoErro.INTEGRA_CONTADOR_RECUSA_SERPRO, "resposta atrasada"),
        ),
    )
    assert atrasada.situacao == "concluida"
    de_novo = await cliente.post(
        f"/v1/integra-contador/operacoes/{operacao_id}/reconciliar", headers=_cab(tenant)
    )
    assert de_novo.json()["situacao"] == "concluida"
    assert _envios(simulador, "CONSDECREC15") == 1


@pytest.mark.parametrize(
    ("estranho", "forma_esperada"),
    [
        (None, ""),
        ("", ""),
        ("1234567890123456", "9" * 16),
        ("123456789012345678", "9" * 18),
        ("x" * 17, "A" * 17),
        ("52998224725-é ٣" + "7" * 40, "99999999999-A A" + "9" * 25),
    ],
)
async def test_id_declaracao_fora_das_17_posicoes_nao_conclui_e_a_consulta_decide(
    cliente, configuracao, sessao_db, monkeypatch, estranho, forma_esperada
) -> None:
    """A coluna guarda o número que a consulta aceita (`numeroDeclaracao`, String 17). Outro valor em `idDeclaracao`
    deixa a operação indeterminada, sem reenvio, e o índice do período traz o número certo."""
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    transmitir = simulador._transmitir

    def trocado(contribuinte: str, dados: dict[str, Any]) -> tuple[Any, Any]:
        mensagens, saida = transmitir(contribuinte, dados)
        return mensagens, {**saida, "idDeclaracao": estranho}

    monkeypatch.setattr(simulador, "_transmitir", trocado)
    resposta = await _declarar(cliente, tenant, "id-1")
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["codigo"] == "INTEGRA_CONTADOR_RESULTADO_INDETERMINADO"
    url = f"/v1/integra-contador/operacoes/{resposta.json()['operacao_id']}"
    aberta = (await cliente.get(url, headers=_cab(tenant))).json()
    assert (aberta["situacao"], aberta["prova"], aberta["dados"]) == ("indeterminada", None, None)
    linha = await sessao_db.get(OperacaoIntegraContador, uuid.UUID(resposta.json()["operacao_id"]))
    forma = json.loads(linha.resposta)
    assert forma["idDeclaracao"] == (
        None if estranho is None else f"str({len(estranho)}): {forma_esperada}"
    )
    assert forma["valoresDevidos"][0]["codigoTributo"].endswith("(4): 9999")
    assert forma["recibo"].startswith("str(")
    assert linha.resposta_sha256 is not None
    for proibido in filter(None, (CONTRIBUINTE, PDF_SIMULADO, estranho)):
        assert proibido not in linha.resposta
    conferida = await cliente.post(
        f"/v1/integra-contador/operacoes/{resposta.json()['operacao_id']}/reconciliar",
        headers=_cab(tenant),
    )
    assert conferida.json()["situacao"] == "concluida"
    assert conferida.json()["numero_declaracao"] == f"{CONTRIBUINTE[:8]}{PA}001"
    assert _envios(simulador, "TRANSDECLARACAO11") == 1


def test_forma_da_resposta_guarda_a_estrutura_e_nao_o_conteudo() -> None:
    recebido = {
        "id": 52998224725,
        "nome": "José da Silva",
        "ok": True,
        "nulo": None,
        "l": ["a-1", False],
    }
    assert integra._forma(recebido) == {
        "id": "int(11): 99999999999",
        "nome": "str(13): AAAA AA AAAAA",
        "ok": True,
        "nulo": None,
        "l": ["str(3): A-9", False],
    }


@pytest.mark.parametrize("estranho", ["123", "123456789012345678", 12345678901234567])
@pytest.mark.parametrize("campo", ["numeroDeclaracao", "numeroDas"])
async def test_indice_com_numero_fora_das_17_posicoes_nao_conclui(
    cliente, configuracao, monkeypatch, campo, estranho
) -> None:
    """Achado M3: pelo índice, "123" concluía a operação e 18 dígitos estouravam a coluna sem erro do catálogo."""
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    if campo == "numeroDas":
        assert (await _declarar(cliente, tenant, "d-0")).status_code == 200
        servico, enviar = (
            "GERARDAS12",
            _das(cliente, tenant, "i-1", tipo="mensal", periodo_apuracao=PA),
        )
    else:
        servico, enviar = "TRANSDECLARACAO11", _declarar(cliente, tenant, "i-1")
    simulador.falhar(servico, 504, depois=True)
    perdida = await enviar
    assert perdida.status_code == 504, perdida.text
    operacoes = simulador._operacoes
    grupo = {"numeroDeclaracao": "indiceDeclaracao", "numeroDas": "indiceDas"}[campo]

    def trocadas(contribuinte: str, pa: str) -> list[dict[str, Any]]:
        return [
            {**o, grupo: {**o[grupo], campo: estranho}} if o.get(grupo) else o
            for o in operacoes(contribuinte, pa)
        ]

    url = f"/v1/integra-contador/operacoes/{perdida.json()['operacao_id']}"
    with monkeypatch.context() as troca:
        troca.setattr(simulador, "_operacoes", trocadas)
        erro = await cliente.post(f"{url}/reconciliar", headers=_cab(tenant))
        assert erro.json()["codigo"] == "INTEGRA_CONTADOR_INACESSIVEL", erro.text
        assert str(estranho) not in erro.text
        aberta = (await cliente.get(url, headers=_cab(tenant))).json()
        assert aberta["situacao"] == "indeterminada"
    certa = await cliente.post(f"{url}/reconciliar", headers=_cab(tenant))
    assert certa.json()["situacao"] == "concluida", certa.text
    assert _envios(simulador, servico) == 1


@pytest.mark.parametrize("indice", [{"numeroDeclaracao": ""}, {"numeroDeclaracao": None}, {}, None])
async def test_original_nao_sai_por_cima_de_declaracao_sem_numero_no_indice(
    cliente, configuracao, monkeypatch, indice
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    assert (await _declarar(cliente, tenant, "o-1")).status_code == 200
    simulador = _simulador(tenant)
    operacao = {"tipoOperacao": "Original", "indiceDeclaracao": indice, "indiceDas": None}
    monkeypatch.setattr(simulador, "_operacoes", lambda *_: [operacao])
    segunda = await _declarar(cliente, tenant, "o-2")
    assert segunda.json()["codigo"] == "INTEGRA_CONTADOR_INACESSIVEL", segunda.text
    assert _envios(simulador, "TRANSDECLARACAO11") == 1


async def test_das_com_numero_fora_das_17_posicoes_fica_indeterminado(
    cliente, configuracao, monkeypatch
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    assert (await _declarar(cliente, tenant, "d-0")).status_code == 200
    simulador = _simulador(tenant)
    gerar = simulador._gerar_das

    def trocado(contribuinte: str, dados: dict[str, Any]) -> tuple[Any, Any]:
        mensagens, saida = gerar(contribuinte, dados)
        detalhe = {**saida[0]["detalhamento"], "numeroDocumento": "070000000000000012"}
        return mensagens, [{**saida[0], "detalhamento": detalhe}]

    monkeypatch.setattr(simulador, "_gerar_das", trocado)
    das = await _das(cliente, tenant, "das-1", tipo="mensal", periodo_apuracao=PA)
    assert das.status_code == 504, das.text
    assert das.json()["codigo"] == "INTEGRA_CONTADOR_RESULTADO_INDETERMINADO"


async def test_consulta_sem_numero_novo_nao_libera_o_reenvio_sozinha(cliente, configuracao) -> None:
    """Ausência no índice não prova que a Receita não recebeu (F-IC-TIMEOUT: persistência tardia).

    A operação continua indeterminada, a mesma chave não reenvia, e só a decisão explícita de quem opera
    (`liberar_reenvio`) a torna reenviável.
    """
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    simulador.falhar("TRANSDECLARACAO11", None)  # queda antes de gravar
    perdida = await _declarar(cliente, tenant, "n-1")
    operacao_id = perdida.json()["operacao_id"]
    url = f"/v1/integra-contador/operacoes/{operacao_id}/reconciliar"
    reconciliada = await cliente.post(url, headers=_cab(tenant))
    assert reconciliada.status_code == 200, reconciliada.text
    assert reconciliada.json()["situacao"] == "indeterminada"
    assert "não prova" in reconciliada.json()["aviso"]
    assert (await _declarar(cliente, tenant, "n-1")).status_code == 504
    assert _envios(simulador, "TRANSDECLARACAO11") == 1

    liberada = await cliente.post(url, json={"liberar_reenvio": True}, headers=_cab(tenant))
    assert liberada.json()["situacao"] == "nao_enviada"
    assert liberada.json()["aviso"] is None
    reenviada = await _declarar(cliente, tenant, "n-1")
    assert reenviada.status_code == 200, reenviada.text
    assert reenviada.json()["operacao_id"] == operacao_id
    assert _envios(simulador, "TRANSDECLARACAO11") == 2
    assert len(simulador.declaracoes[(CONTRIBUINTE, PA)]) == 1


async def test_operacao_ainda_enviando_nunca_e_liberada(cliente, configuracao, sessao_db) -> None:
    """`enviando` pode ser a chamada original em andamento: nem a decisão de quem opera a libera."""
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    operacao = OperacaoIntegraContador(
        tenant_id=uuid.UUID(tenant["id"]),
        chave_idempotencia="em-voo",
        hash_pedido="0" * 64,
        ambiente="simulacao",
        id_servico="TRANSDECLARACAO11",
        contribuinte=CONTRIBUINTE,
        periodo_apuracao=PA,
        situacao="enviando",
        pedido={},
        antes={"declaracoes": [], "das": []},
    )
    sessao_db.add(operacao)
    await sessao_db.commit()
    url = f"/v1/integra-contador/operacoes/{operacao.id}/reconciliar"
    consultada = await cliente.post(url, headers=_cab(tenant))
    assert consultada.json()["situacao"] == "enviando"
    assert consultada.json()["aviso"]
    recusada = await cliente.post(url, json={"liberar_reenvio": True}, headers=_cab(tenant))
    assert recusada.status_code == 409
    assert recusada.json()["codigo"] == "INTEGRA_CONTADOR_OPERACAO_EM_ABERTO"
    lida = await cliente.get(f"/v1/integra-contador/operacoes/{operacao.id}", headers=_cab(tenant))
    assert lida.json()["situacao"] == "enviando"


async def test_retificadora_perdida_antes_nao_confunde_a_original_com_a_nova(
    cliente, configuracao
) -> None:
    """O índice já tinha a original: só número **novo** prova que a retificadora chegou."""
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    assert (await _declarar(cliente, tenant, "a-1")).status_code == 200
    simulador.falhar("TRANSDECLARACAO11", 503)
    perdida = await _declarar(cliente, tenant, "a-2", _declaracao(tipo="retificadora"))
    assert perdida.status_code == 504
    reconciliada = await cliente.post(
        f"/v1/integra-contador/operacoes/{perdida.json()['operacao_id']}/reconciliar",
        headers=_cab(tenant),
    )
    assert reconciliada.json()["situacao"] == "indeterminada"
    assert reconciliada.json()["numero_declaracao"] is None


async def test_indice_sem_procuracao_e_recusa_e_nao_envia(cliente, configuracao) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    simulador.procuracao_universal = False
    recusa = await _declarar(cliente, tenant, "s-1")
    assert recusa.json()["codigo"] == "INTEGRA_CONTADOR_PROCURACAO_AUSENTE"
    assert _envios(simulador, "TRANSDECLARACAO11") == 0
    simulador.procuracao_universal = True  # o contribuinte outorgou no e-CAC: a mesma chave segue
    assert (await _declarar(cliente, tenant, "s-1")).status_code == 200


async def test_indice_inacessivel_nao_envia_e_a_chave_tenta_de_novo(cliente, configuracao) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    for _ in range(3):
        simulador.falhar("CONSDECLARACAO13", 503)
    falhou = await _declarar(cliente, tenant, "i-1")
    assert falhou.status_code == 503
    assert falhou.json()["retryable"] is True
    assert _envios(simulador, "TRANSDECLARACAO11") == 0
    assert (await _declarar(cliente, tenant, "i-1")).status_code == 200


# -- DAS --------------------------------------------------------------------------------------------------------


async def test_das_mensal_cobranca_avulso_e_processo(cliente, configuracao) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    sem_declaracao = await _das(cliente, tenant, "g-0", tipo="mensal", periodo_apuracao=PA)
    assert sem_declaracao.status_code == 422
    assert sem_declaracao.json()["mensagens"][0]["codigo"].endswith("MSG_ISN_005")

    assert (await _declarar(cliente, tenant, "g-d")).status_code == 200
    mensal = await _das(
        cliente, tenant, "g-1", tipo="mensal", periodo_apuracao=PA, data_consolidacao="20261130"
    )
    assert mensal.status_code == 200, mensal.text
    numero_das = mensal.json()["numero_das"]
    assert len(numero_das) == 17
    repetida = await _das(
        cliente, tenant, "g-1", tipo="mensal", periodo_apuracao=PA, data_consolidacao="20261130"
    )
    assert repetida.json()["numero_das"] == numero_das
    assert (
        _envios(simulador, "GERARDAS12") == 2
    )  # a recusa sem declaração e esta; a repetição não chamou

    cobranca = await _das(cliente, tenant, "g-2", tipo="cobranca", periodo_apuracao=PA)
    assert cobranca.json()["situacao"] == "concluida"
    avulso = await _das(
        cliente,
        tenant,
        "g-3",
        tipo="avulso",
        periodo_apuracao=PA,
        tributos=[{"codigo": 1007, "valor": "20.00", "uf": "GO"}],
        prorrogacao_especial=1,
        data_consolidacao="20261130",
    )
    assert avulso.json()["situacao"] == "concluida", avulso.text
    simples = await _das(
        cliente,
        tenant,
        "g-5",
        tipo="avulso",
        periodo_apuracao=PA,
        tributos=[{"codigo": 1001, "valor": "11.00"}],
    )
    enviado = json.loads(json.loads(simples.json()["prova"]["corpo"])["pedidoDados"]["dados"])
    assert enviado == {"periodoApuracao": PA, "listaTributos": [{"codigo": 1001, "valor": 11.0}]}
    simulador.processos[12345678901234567] = Decimal("80.00")
    processo = await _das(
        cliente, tenant, "g-4", tipo="processo", numero_processo=12345678901234567
    )
    assert processo.json()["periodo_apuracao"] is None

    extrato = await cliente.get(
        f"/v1/integra-contador/pgdasd/das/{numero_das}/extrato",
        params={"ambiente": "simulacao", "contribuinte": CONTRIBUINTE},
        headers=_cab(tenant),
    )
    assert extrato.json()["dados"]["numeroDas"] == numero_das


async def test_das_perdido_reconcilia_pelo_indice_e_processo_nao_reconcilia(
    cliente, configuracao
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    assert (await _declarar(cliente, tenant, "h-d")).status_code == 200
    simulador.falhar("GERARDAS12", 500, depois=True)
    perdido = await _das(cliente, tenant, "h-1", tipo="mensal", periodo_apuracao=PA)
    reconciliado = await cliente.post(
        f"/v1/integra-contador/operacoes/{perdido.json()['operacao_id']}/reconciliar",
        headers=_cab(tenant),
    )
    assert reconciliado.json()["situacao"] == "concluida"
    assert reconciliado.json()["dados"]["extrato"]["nomeArquivo"].startswith("PGDASD-EXTRATO-")

    simulador.processos[1] = Decimal("50.00")
    simulador.falhar("GERARDASPROCESSO18", 504, depois=True)
    processo = await _das(cliente, tenant, "h-2", tipo="processo", numero_processo=1)
    sem_consulta = await cliente.post(
        f"/v1/integra-contador/operacoes/{processo.json()['operacao_id']}/reconciliar",
        headers=_cab(tenant),
    )
    assert sem_consulta.status_code == 504
    assert "processo" in sem_consulta.json()["detail"]


async def test_reconciliacao_sem_resposta_da_consulta_mantem_a_operacao_aberta(
    cliente, configuracao
) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    simulador.falhar("TRANSDECLARACAO11", 504)
    operacao_id = (await _declarar(cliente, tenant, "q-1")).json()["operacao_id"]
    for _ in range(3):
        simulador.falhar("CONSDECLARACAO13", 503)
    falhou = await cliente.post(
        f"/v1/integra-contador/operacoes/{operacao_id}/reconciliar", headers=_cab(tenant)
    )
    assert falhou.status_code == 503
    lida = await cliente.get(f"/v1/integra-contador/operacoes/{operacao_id}", headers=_cab(tenant))
    assert lida.json()["situacao"] == "indeterminada"
    assert lida.json()["prova"] is None and lida.json()["dados"] is None


@pytest.mark.parametrize(
    "corpo",
    [
        {"tipo": "mensal"},
        {"tipo": "processo", "numero_processo": 1, "periodo_apuracao": PA},
        {"tipo": "avulso", "periodo_apuracao": PA},
        {"tipo": "cobranca", "periodo_apuracao": PA, "data_consolidacao": "20261130"},
    ],
)
async def test_das_recusa_campos_fora_do_tipo(cliente, configuracao, corpo) -> None:
    tenant = await _tenant(cliente)
    resposta = await _das(cliente, tenant, "x", **corpo)
    assert resposta.status_code == 422


# -- consultas e cálculo ----------------------------------------------------------------------------------------


async def test_consultas_do_pgdasd(cliente, configuracao) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    vazio = await _consultar(cliente, tenant, "declaracoes", ano_calendario="2026")
    assert vazio.status_code == 422
    assert vazio.json()["mensagens"][0]["codigo"].endswith("MSG_ISN_027")
    for parametros in ({}, {"ano_calendario": "2026", "periodo_apuracao": PA}):
        assert (await _consultar(cliente, tenant, "declaracoes", **parametros)).status_code == 422

    numero = (await _declarar(cliente, tenant, "k-1")).json()["numero_declaracao"]
    por_ano = await _consultar(cliente, tenant, "declaracoes", ano_calendario="2026")
    assert por_ano.json()["id_servico"] == "CONSDECLARACAO13"
    assert len(por_ano.json()["resposta_sha256"]) == 64
    ultima = await _consultar(cliente, tenant, "declaracoes/ultima", periodo_apuracao=PA)
    assert ultima.json()["dados"]["numeroDeclaracao"] == numero
    pelo_numero = await _consultar(cliente, tenant, f"declaracoes/{numero}")
    assert pelo_numero.json()["dados"]["declaracao"]["pdf"]


async def test_calculo_sem_transmitir(cliente, configuracao) -> None:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    simulador = _simulador(tenant)
    url = "/v1/integra-contador/pgdasd/declaracoes/calculo"
    calculo = await cliente.post(url, json=_declaracao(confirmar=False), headers=_cab(tenant))
    assert calculo.status_code == 200, calculo.text
    assert calculo.json()["dados"]["idDeclaracao"] is None
    assert [
        {"codigoTributo": v["codigoTributo"], "valor": f"{Decimal(str(v['valor'])):.2f}"}
        for v in calculo.json()["valores_conferidos"]
    ] == VALORES_DA_PREVIA
    assert not simulador.declaracoes

    simulador.falhar("TRANSDECLARACAO11", 504)
    perdida = await cliente.post(url, json=_declaracao(confirmar=False), headers=_cab(tenant))
    assert perdida.status_code == 503
    assert perdida.json()["codigo"] == "INTEGRA_CONTADOR_INACESSIVEL"
    recusa = await cliente.post(
        url, json=_declaracao(tipo="retificadora", confirmar=False), headers=_cab(tenant)
    )
    assert recusa.json()["mensagens"][0]["codigo"].endswith("MSG_ISN_041")


# -- isolamento -------------------------------------------------------------------------------------------------


async def test_operacao_de_outro_tenant_e_nao_encontrada(cliente, configuracao) -> None:
    a, b = await _tenant(cliente), await _tenant(cliente)
    await _configurar(cliente, a)
    await _configurar(cliente, b)
    operacao_id = (await _declarar(cliente, a, "o-1")).json()["operacao_id"]
    for metodo, sufixo in (("get", ""), ("post", "/reconciliar")):
        resposta = await getattr(cliente, metodo)(
            f"/v1/integra-contador/operacoes/{operacao_id}{sufixo}", headers=_cab(b)
        )
        assert resposta.status_code == 404
        assert resposta.json()["codigo"] == "INTEGRA_CONTADOR_OPERACAO_NAO_ENCONTRADA"
    # A mesma chave em outro tenant é outra operação.
    assert (await _declarar(cliente, b, "o-1")).json()["operacao_id"] != operacao_id


async def test_tenant_com_prova_na_receita_nao_e_apagado_em_cascata(sessao_db) -> None:
    """A prova de declaração transmitida segue a guarda fiscal (CTN art. 173, `app/fiscal/retencao.py`): apagar o
    tenant não a leva junto (`ON DELETE RESTRICT`). A credencial, que é só segredo, vai com o tenant.

    Tenants criados direto no banco, sem evento de auditoria: com evento, o próprio gatilho append-only de
    `auditoria_eventos` já recusaria o `DELETE` e o teste não provaria nada desta tabela.
    """
    from sqlalchemy import delete
    from sqlalchemy.exc import IntegrityError

    def novo() -> Tenant:
        return Tenant(
            slug=f"guarda-{uuid.uuid4().hex[:8]}",
            nome="Guarda",
            api_key_hash=uuid.uuid4().hex,
            api_key_prefix="p",
        )

    com_prova, so_credencial = novo(), novo()
    sessao_db.add_all([com_prova, so_credencial])
    await sessao_db.flush()
    for tenant in (com_prova, so_credencial):
        sessao_db.add(
            CredencialIntegraContador(
                tenant_id=tenant.id, contratante_cnpj=CONTRATANTE, credencial_selada=b"\x00"
            )
        )
    sessao_db.add(
        OperacaoIntegraContador(
            tenant_id=com_prova.id,
            chave_idempotencia="guarda-1",
            hash_pedido="0" * 64,
            ambiente="simulacao",
            id_servico="TRANSDECLARACAO11",
            contribuinte=CONTRIBUINTE,
            periodo_apuracao=PA,
            situacao="concluida",
            pedido={},
            antes={},
            resposta="{}",
        )
    )
    await sessao_db.commit()
    ids = (com_prova.id, so_credencial.id)

    with pytest.raises(IntegrityError):
        await sessao_db.execute(delete(Tenant).where(Tenant.id == ids[0]))
    await sessao_db.rollback()
    assert await sessao_db.scalar(select(OperacaoIntegraContador)) is not None

    await sessao_db.execute(delete(Tenant).where(Tenant.id == ids[1]))
    await sessao_db.commit()
    restantes = (await sessao_db.scalars(select(CredencialIntegraContador))).all()
    assert [c.tenant_id for c in restantes] == [ids[0]]
