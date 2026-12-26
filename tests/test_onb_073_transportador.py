"""ONB-073/080: RNTRC, TAF e registro estadual no cofre, por CNPJ, e o uso deles na emissão quando o pedido não os traz.

Números sintéticos. PostgreSQL real e autorizador falso.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import pytest
from app.contrato_v2 import exemplos_transporte as exemplos
from app.core import resiliencia
from app.core.crypto import ErroDeCriptografia
from app.core.vault import obter_cofre
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.credencial_transportador import CredencialTransportador
from app.transportes import registro
from lxml import etree
from sqlalchemy import func, select

from tests.contrato_v2_tags_comum import com
from tests.contrato_v2_transportes_comum import contar, emitir, ler, na_svc, pedido, preparar
from tests.nfe_comum import tenant_com_escopo
from tests.test_contrato_v2_tags_rotas import _complementar, _prestador, novo
from tests.test_transportes_repeticao import ROTAS

ROTA = "/v2/transportador/credenciais"
EMITENTE = exemplos.CNPJ_EMITENTE
OUTRO = "22333444000181"
NUMEROS = {"rntrc": "87654321", "taf": "210987654321", "registro_estadual": "5" * 25}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await preparar(sessao_db, transporte_falso)


async def gravar(cliente, tenant, tipo: str = "rntrc", **extra: Any):
    corpo = {"cnpj": EMITENTE, "tipo": tipo, "numero": NUMEROS[tipo], **extra}
    return await cliente.put(ROTA, json=corpo, headers=tenant["cabecalho"])


async def _gravado(cliente, tenant, tipo: str, **extra: Any) -> None:
    resposta = await gravar(cliente, tenant, tipo, **extra)
    assert resposta.status_code == 200, resposta.text


async def _texto(cliente, tenant, modelo: str, ref: str, tag: str) -> list[str | None]:
    resposta = await ler(cliente, tenant, f"/v2/{modelo}/documentos/{ref}/xml")
    assert resposta.status_code == 200, resposta.text
    return [e.text for e in etree.fromstring(resposta.content).iter(f"{{*}}{tag}")]


# ------------------------------------------------------------------ cofre


@pytest.mark.parametrize("tipo", NUMEROS)
async def test_onb_073_registro_vai_selado_e_so_metadados_voltam(
    tipo, cliente, tenant_pronto, sessao_db, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    resposta = await gravar(cliente, tenant_pronto, tipo, validade="2027-05-31")
    assert resposta.status_code == 200, resposta.text
    dados = resposta.json()
    assert set(dados) == {
        "cnpj", "tipo", "configurado", "validade", "criado_em", "atualizado_em",
    }  # fmt: skip
    assert (dados["cnpj"], dados["tipo"], dados["configurado"]) == (EMITENTE, tipo, True)
    assert dados["validade"] == "2027-05-31"
    lista = await cliente.get(ROTA, headers=tenant_pronto["cabecalho"])
    assert lista.json() == [dados]
    numero = NUMEROS[tipo]
    assert numero not in resposta.text + lista.text + caplog.text

    linha = (await sessao_db.scalars(select(CredencialTransportador))).one()
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    assert numero.encode() not in linha.numero_selado
    contexto = registro.aad(tenant_id, EMITENTE, tipo)
    assert obter_cofre().abrir(linha.numero_selado, aad=contexto) == numero.encode()
    # O blob copiado para outro CNPJ, tipo ou tenant não abre.
    for errado in (
        registro.aad(tenant_id, OUTRO, tipo),
        registro.aad(tenant_id, EMITENTE, "x"),
        registro.aad(uuid.uuid4(), EMITENTE, tipo),
    ):
        with pytest.raises(ErroDeCriptografia) as erro:
            obter_cofre().abrir(linha.numero_selado, aad=errado)
        assert numero not in str(erro.value)
    trilha = await sessao_db.scalar(
        select(AuditoriaEvento).where(AuditoriaEvento.acao == "v2.transportador.credencial.gravar")
    )
    assert trilha is not None and numero not in str(trilha.detalhe)


async def test_onb_073_trocar_atualiza_a_linha_e_cnpj_e_tipo_separam(
    cliente, tenant_pronto, sessao_db
) -> None:
    await _gravado(cliente, tenant_pronto, "rntrc", validade="2027-01-01")
    await _gravado(cliente, tenant_pronto, "rntrc", numero="11112222")
    await _gravado(cliente, tenant_pronto, "taf")
    await _gravado(cliente, tenant_pronto, "rntrc", cnpj="22.333.444/0001-81")
    lista = (await cliente.get(ROTA, headers=tenant_pronto["cabecalho"])).json()
    assert [(c["cnpj"], c["tipo"], c["validade"]) for c in lista] == [
        (EMITENTE, "rntrc", None),
        (EMITENTE, "taf", None),
        (OUTRO, "rntrc", None),
    ]
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    lido = await registro.do_cofre(sessao_db, tenant_id, cnpj=EMITENTE, tipo="rntrc")
    assert lido == "11112222"


@pytest.mark.parametrize(
    ("extra", "campo"),
    [
        ({"numero": "1234567"}, "numero"),
        ({"numero": "123456789"}, "numero"),
        ({"numero": "1234567a"}, "numero"),
        ({"numero": "12345678\n"}, "numero"),
        ({"numero": "١٢٣٤٥٦٧٨"}, "numero"),
        ({"tipo": "taf", "numero": "12345678"}, "numero"),
        ({"tipo": "registro_estadual", "numero": "1" * 24}, "numero"),
        ({"cnpj": "22333444000182"}, "cnpj"),
        ({"cnpj": "123"}, "cnpj"),
        ({"tipo": "csc"}, "tipo"),
        ({"extra": "campo"}, "extra"),
    ],
)
async def test_onb_073_recusa_o_formato_sem_ecoar_o_numero(
    extra, campo, cliente, tenant_pronto, sessao_db, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    corpo = {"cnpj": EMITENTE, "tipo": "rntrc", "numero": NUMEROS["rntrc"], **extra}
    resposta = await cliente.put(ROTA, json=corpo, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 422 and campo in resposta.text
    numero = corpo["numero"].strip()
    assert numero not in resposta.text and numero not in caplog.text
    assert await sessao_db.scalar(select(func.count()).select_from(CredencialTransportador)) == 0


async def test_onb_073_outro_tenant_nao_ve_nem_usa(cliente, tenant_pronto, sessao_db) -> None:
    await _gravado(cliente, tenant_pronto, "rntrc")
    outro = await tenant_com_escopo(cliente)
    assert (await cliente.get(ROTA, headers=outro["cabecalho"])).json() == []
    capacidades = await cliente.get("/v2/capacidades", headers=outro["cabecalho"])
    assert capacidades.json()["transportador"] == {"rntrcConfigurado": {}}
    outro_id = uuid.UUID(outro["tenant"]["id"])
    assert await registro.do_cofre(sessao_db, outro_id, cnpj=EMITENTE, tipo="rntrc") is None


async def test_onb_073_capacidades_dizem_so_sim_por_cnpj_com_rntrc(cliente, tenant_pronto) -> None:
    """ONB-T29: mapa por CNPJ do estabelecimento; o TAF sozinho não conta como RNTRC."""
    await _gravado(cliente, tenant_pronto, "taf", cnpj=OUTRO)
    await _gravado(cliente, tenant_pronto, "rntrc")
    resposta = await cliente.get("/v2/capacidades", headers=tenant_pronto["cabecalho"])
    assert resposta.json()["transportador"] == {"rntrcConfigurado": {EMITENTE: True}}
    assert NUMEROS["rntrc"] not in resposta.text


# ------------------------------------------------------------------ uso na emissão


def _sem_rntrc(modelo: str) -> dict[str, Any]:
    """O corpo que o cliente DZ23 monta: `rodo` vazio."""
    if modelo == "mdfe":
        return com(_prestador(), "documento.infModal.rodo.infANTT.RNTRC", ...)
    caminho = "documento.infCTeNorm.infModal" if modelo == "cte" else "documento.infModal"
    return com(novo(modelo), caminho, {"versaoModal": "4.00", "rodo": {}})


RODOVIARIOS = ("cte", "cte-simplificado", "mdfe")


@pytest.mark.parametrize("modelo", RODOVIARIOS)
async def test_onb_073_rntrc_do_cofre_vai_ao_xml_quando_o_pedido_nao_o_traz(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    await _gravado(cliente, tenant_pronto, "rntrc")
    corpo = _sem_rntrc(modelo)
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"
    achados = await _texto(cliente, tenant_pronto, modelo, corpo["referencia"], "RNTRC")
    assert achados[0] == NUMEROS["rntrc"]
    # O hash é o do corpo recebido: trocar o cofre não transforma a repetição em conflito nem em nova emissão.
    await _gravado(cliente, tenant_pronto, "rntrc", numero="11112222")
    repetida = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert repetida.status_code == 200 and sefaz.envios["documento"] == 1


@pytest.mark.parametrize("modelo", RODOVIARIOS)
async def test_onb_073_rntrc_do_pedido_prevalece_sobre_o_do_cofre(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    await _gravado(cliente, tenant_pronto, "rntrc")
    corpo = _prestador() if modelo == "mdfe" else novo(modelo)
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    achados = await _texto(cliente, tenant_pronto, modelo, corpo["referencia"], "RNTRC")
    assert achados[0] == "12345678"


@pytest.mark.parametrize("modelo", RODOVIARIOS)
async def test_onb_073_080_sem_rntrc_nos_dois_lugares_e_rntrc_ausente(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """O de outro CNPJ do tenant não serve; nada é numerado, gravado nem enviado."""
    await _gravado(cliente, tenant_pronto, "rntrc", cnpj=OUTRO)
    corpo = _sem_rntrc(modelo)
    recusada = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert recusada.status_code == 422, recusada.text
    assert recusada.json()["codigo"] == "RNTRC_AUSENTE"
    assert recusada.json()["detalhes"][0]["campo"].endswith("RNTRC")
    assert sefaz.envios["documento"] == 0 and await contar(DocumentoV2) == 0
    await _gravado(cliente, tenant_pronto, "rntrc")
    aceita = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert aceita.status_code == 201 and aceita.json()["numero"] == 1


async def test_onb_073_mdfe_interno_de_prestador_leva_o_do_cofre_e_dispensa_quando_nao_ha(
    cliente, tenant_pronto, sefaz
) -> None:
    """F108 só exige na interestadual: na interna, sem cadastro, o grupo sai sem o RNTRC."""
    interno = com(_sem_rntrc("mdfe"), "documento.ide.UFFim", "GO")
    interno["documento"]["ide"].pop("infPercurso")
    sem = await emitir(cliente, tenant_pronto, "mdfe", interno)
    assert sem.status_code == 201, sem.text
    assert NUMEROS["rntrc"] not in await _texto(
        cliente, tenant_pronto, "mdfe", interno["referencia"], "RNTRC"
    )
    await _gravado(cliente, tenant_pronto, "rntrc")
    outro = {**interno, "referencia": uuid.uuid4().hex}
    assert (await emitir(cliente, tenant_pronto, "mdfe", outro)).status_code == 201
    achados = await _texto(cliente, tenant_pronto, "mdfe", outro["referencia"], "RNTRC")
    assert achados[0] == NUMEROS["rntrc"]


async def test_onb_073_rntrc_do_cofre_nao_entra_onde_o_leiaute_nao_o_pede(
    cliente, tenant_pronto, sefaz
) -> None:
    """Carga própria (`tpEmit` 2) e CT-e complementar (sem modal) saem sem ele."""
    await _gravado(cliente, tenant_pronto, "rntrc")
    for modelo, corpo in (("mdfe", novo("mdfe")), ("cte", _complementar())):
        resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
        assert resposta.status_code == 201, resposta.text
        achados = await _texto(cliente, tenant_pronto, modelo, corpo["referencia"], "RNTRC")
        assert NUMEROS["rntrc"] not in achados


def _passageiros(*, interna: bool, uf: str = "GO") -> dict[str, Any]:
    corpo = novo("cteos")
    rodo = corpo["documento"]["infCTeNorm"]["infModal"]["rodoOS"]
    rodo.pop("TAF")
    if interna:
        municipio = {"GO": "5208707", "MG": "3106200"}[uf]
        corpo["documento"]["ide"] |= {
            "CFOP": "5357" if uf == "GO" else "6357",
            "UFIni": uf, "cMunIni": municipio, "UFFim": uf, "cMunFim": municipio,
        }  # fmt: skip
        corpo["documento"]["ide"].pop("xMunIni", None)
        corpo["documento"]["ide"].pop("xMunFim", None)
        corpo["documento"]["ide"].pop("infPercurso", None)
    return corpo


@pytest.mark.parametrize(
    ("interna", "tag", "tipo"),
    [(False, "TAF", "taf"), (True, "NroRegEstadual", "registro_estadual")],
)
async def test_onb_073_150_cteos_leva_taf_ou_registro_estadual_do_cofre(
    interna, tag, tipo, cliente, tenant_pronto, sefaz
) -> None:
    corpo = _passageiros(interna=interna)
    outro_tipo = "taf" if interna else "registro_estadual"
    await _gravado(cliente, tenant_pronto, outro_tipo)
    recusada = await emitir(cliente, tenant_pronto, "cteos", corpo)
    assert recusada.status_code == 422 and recusada.json()["codigo"] == "TAF_AUSENTE"
    assert recusada.json()["detalhes"][0]["campo"].endswith(f"rodoOS.{tag}")
    assert sefaz.envios["documento"] == 0
    await _gravado(cliente, tenant_pronto, tipo)
    aceita = await emitir(cliente, tenant_pronto, "cteos", corpo)
    assert aceita.status_code == 201, aceita.text
    assert await _texto(cliente, tenant_pronto, "cteos", corpo["referencia"], tag) == [
        NUMEROS[tipo]
    ]


async def test_onb_073_taf_e_registro_estadual_do_pedido_prevalecem(
    cliente, tenant_pronto, sefaz
) -> None:
    await _gravado(cliente, tenant_pronto, "taf")
    await _gravado(cliente, tenant_pronto, "registro_estadual")
    interna = _passageiros(interna=True)
    interna["documento"]["infCTeNorm"]["infModal"]["rodoOS"]["NroRegEstadual"] = "1" * 25
    for corpo, tag, esperado in (
        (novo("cteos"), "TAF", "123456789012"),
        (interna, "NroRegEstadual", "1" * 25),
    ):
        aceita = await emitir(cliente, tenant_pronto, "cteos", corpo)
        assert aceita.status_code == 201, aceita.text
        achados = await _texto(cliente, tenant_pronto, "cteos", corpo["referencia"], tag)
        assert achados == [esperado]


async def test_onb_073_registro_estadual_do_cofre_so_vale_na_uf_do_emitente(
    cliente, tenant_pronto, sefaz
) -> None:
    await _gravado(cliente, tenant_pronto, "registro_estadual")
    await _gravado(cliente, tenant_pronto, "taf")
    recusada = await emitir(cliente, tenant_pronto, "cteos", _passageiros(interna=True, uf="MG"))
    assert recusada.status_code == 422 and recusada.json()["codigo"] == "TAF_AUSENTE"


async def test_onb_073_cteos_com_taf_e_registro_estadual_e_422(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = novo("cteos")
    corpo["documento"]["infCTeNorm"]["infModal"]["rodoOS"]["NroRegEstadual"] = "1" * 25
    recusada = await emitir(cliente, tenant_pronto, "cteos", corpo)
    assert recusada.status_code == 422 and recusada.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_onb_073_corpo_obsoleto_e_rota_v1_tambem_usam_o_cofre(
    cliente, tenant_pronto, sefaz
) -> None:
    antigo = pedido("cte")
    antigo.pop("rntrc")
    recusado = await emitir(cliente, tenant_pronto, "cte", antigo)
    assert recusado.json()["codigo"] == "RNTRC_AUSENTE"
    gerar = {k: v for k, v in ROTAS["cte"].corpo().items() if k not in ("rntrc", "ambiente")}
    na_v1 = await cliente.post(
        "/v1/transportes/cte", json=gerar, headers=tenant_pronto["cabecalho"]
    )
    assert na_v1.status_code == 422 and na_v1.json()["codigo"] == "RNTRC_AUSENTE"
    await _gravado(cliente, tenant_pronto, "rntrc")
    assert (await emitir(cliente, tenant_pronto, "cte", antigo)).status_code == 201


# ------------------------------------------------------------------ precedência fora do caminho normal


@pytest.mark.parametrize("no_pedido", [True, False])
@pytest.mark.parametrize("modelo", ["cte", "cte-simplificado", "cteos"])
async def test_onb_073_142_precedencia_pela_svc_e_a_do_caminho_normal(
    modelo, no_pedido, cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
) -> None:
    """O número do pedido prevalece e o do cofre completa, no XML que a SVC recebe."""
    tipo, tag = ("taf", "TAF") if modelo == "cteos" else ("rntrc", "RNTRC")
    urls = await na_svc(sessao_db, transporte_falso, sefaz, modelo)
    await _gravado(cliente, tenant_pronto, tipo)
    if no_pedido:
        corpo = novo(modelo)
    else:
        corpo = _passageiros(interna=False) if modelo == "cteos" else _sem_rntrc(modelo)
    corpo = com(corpo, "documento.ide.tpEmis", "8")
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado" and len(urls) == 2
    achados = await _texto(cliente, tenant_pronto, modelo, corpo["referencia"], tag)
    do_pedido = {"taf": "123456789012", "rntrc": "12345678"}[tipo]
    assert achados == [do_pedido if no_pedido else NUMEROS[tipo]]


async def test_onb_073_na_svc_sem_o_numero_nada_sai_nem_para_o_status(
    cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
) -> None:
    urls = await na_svc(sessao_db, transporte_falso, sefaz, "cte")
    corpo = com(_sem_rntrc("cte"), "documento.ide.tpEmis", "8")
    resposta = await emitir(cliente, tenant_pronto, "cte", corpo)
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "RNTRC_AUSENTE"
    assert urls == [] and await contar(DocumentoV2) == 0


async def test_onb_073_nova_tentativa_usa_o_cofre_de_agora_e_o_mesmo_numero(
    cliente, tenant_pronto, sefaz
) -> None:
    await _gravado(cliente, tenant_pronto, "rntrc")
    sefaz.cstat = "203"
    primeira = _sem_rntrc("cte")
    assert (await emitir(cliente, tenant_pronto, "cte", primeira)).json()["estado"] == "rejeitado"
    await _gravado(cliente, tenant_pronto, "rntrc", numero="11112222")
    sefaz.cstat = "100"
    nova = {**_sem_rntrc("cte"), "substitui_referencia": primeira["referencia"]}
    resposta = await emitir(cliente, tenant_pronto, "cte", nova)
    assert resposta.status_code == 201 and resposta.json()["numero"] == 1, resposta.text
    achados = await _texto(cliente, tenant_pronto, "cte", nova["referencia"], "RNTRC")
    assert achados == ["11112222"]


async def test_onb_073_offline_regulariza_o_xml_assinado_mesmo_com_o_cofre_trocado(
    cliente, tenant_pronto, sefaz
) -> None:
    await _gravado(cliente, tenant_pronto, "rntrc")
    corpo = _sem_rntrc("cte")
    corpo["documento"]["ide"] |= {
        "tpEmis": "2",
        "dhCont": "2026-12-10T14:00:00-03:00",
        "xJust": "SEM COMUNICACAO COM O AUTORIZADOR",
    }
    emitido = await emitir(cliente, tenant_pronto, "cte", corpo)
    assert emitido.json()["estado"] == "em_contingencia", emitido.text
    await _gravado(cliente, tenant_pronto, "rntrc", numero="11112222")
    enviado = await cliente.post(
        f"/v1/contingencia/{emitido.json()['chave']}/transmitir",
        headers=tenant_pronto["cabecalho"],
    )
    assert enviado.status_code == 200, enviado.text
    achados = await _texto(cliente, tenant_pronto, "cte", corpo["referencia"], "RNTRC")
    assert achados == [NUMEROS["rntrc"]]


async def test_onb_073_gravacoes_simultaneas_deixam_uma_linha(
    cliente, tenant_pronto, sessao_db
) -> None:
    respostas = await asyncio.gather(
        *(gravar(cliente, tenant_pronto, numero=f"1111222{n}") for n in range(4))
    )
    assert [r.status_code for r in respostas] == [200] * 4, [r.text for r in respostas]
    assert await sessao_db.scalar(select(func.count()).select_from(CredencialTransportador)) == 1


async def test_onb_073_credencial_ilegivel_e_422_que_diz_o_que_recadastrar(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await _gravado(cliente, tenant_pronto, "rntrc")
    linha = (await sessao_db.scalars(select(CredencialTransportador))).one()
    linha.numero_selado = linha.numero_selado[:-1] + bytes([linha.numero_selado[-1] ^ 1])
    await sessao_db.commit()
    resposta = await emitir(cliente, tenant_pronto, "cte", _sem_rntrc("cte"))
    assert resposta.status_code == 422 and "registro do transportador" in resposta.text
    assert sefaz.envios["documento"] == 0 and await contar(DocumentoV2) == 0
