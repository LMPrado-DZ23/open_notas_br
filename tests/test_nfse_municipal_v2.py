"""`/v2/nfse-municipal` (ONB-130, ONB-132, ONB-133): a NFS-e ABRASF 2.04 pelo contrato v2, com PostgreSQL real.

O município é fictício, e o transporte é o dublê `TransporteMunicipal`, com retornos no leiaute oficial; nada fica travado
no banco enquanto ele responde (vigia estrito).
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import date
from typing import Any

import pytest
from app.api.v1 import emissoes, nfe_emissao
from app.certificates.cofre import ErroCertificado
from app.contrato_v2 import nfse_municipal
from app.core.cota_emissao import EmissaoCota
from app.core.fiscal import hoje_em_brasilia
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.nfse.abrasf204.driver import ErroTransporteAbrasf
from app.nfse.abrasf204.esquema import NS_NFSE
from app.nfse.abrasf204.soap import Operacao
from app.nfse.resiliencia import registro_padrao
from sqlalchemy import select, update

from tests.apoio_abrasf204 import (
    CNPJ_PRESTADOR,
    IBGE_FICTICIO,
    envelope_soap,
    lista_erros,
    resposta,
    retorno_substituicao,
)
from tests.apoio_emissao_municipal import (
    NUMERO_NFSE,
    SERIE,
    TransporteMunicipal,
    cancelamento_ok,
    cancelamento_recusado,
    configurar_municipal,
    consulta_lote,
    consulta_ok,
    consulta_sem_nota,
    dados_do_envio,
    enviar_certificado,
    gerar_ok,
    gerar_recusado,
    lote_com_erro,
    lote_processado,
    lote_sincrono_ok,
    recepcao_ok,
    registrar_municipio,
    remover_municipio,
)
from tests.contrato_v2_nfse_comum import corpo as corpo_nacional
from tests.contrato_v2_transportes_comum import contar, gravar, linha, referencia
from tests.nfe_comum import tenant_com_escopo
from tests.test_fase2_certificado import SENHA, gerar_pfx

BASE = "/v2/nfse-municipal/documentos"
LOTES = "/v2/nfse-municipal/lotes"
FORTALEZA = "2304400"
N = f"{{{NS_NFSE}}}"
CANCELAR = {"c_motivo": "2", "x_motivo": "Servico nao foi prestado ao tomador"}
VALORES = "documento__valores"
#: Município de incidência do ISSQN do corpo padrão (Goiânia, na tabela do IBGE).
INCIDENCIA = "5208707"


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
    )
    app_teste.dependency_overrides[emissoes.obter_transporte_municipal] = lambda: duble
    return duble


async def _tenant(cliente, sessao, municipio: str = IBGE_FICTICIO) -> dict[str, Any]:
    dados = await tenant_com_escopo(cliente)
    tenant = {**dados["tenant"], "api_key": dados["cabecalho"]["X-API-Key"]}
    await configurar_municipal(
        cliente, sessao, tenant, codigo=municipio, extra={"incentivo_fiscal": False}
    )
    await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)
    return tenant


@pytest.fixture
async def prestador(cliente, sessao_db, transporte):
    tenant = await _tenant(cliente, sessao_db)
    await registrar_municipio(sessao_db)
    return tenant


def corpo(**trocas: Any) -> dict[str, Any]:
    """O corpo da NFS-e do contrato, no que o RPS comporta."""
    base: dict[str, Any] = {
        "emitente__xNome": None,
        "emitente__IM": "12345",
        "documento__cLocEmi": IBGE_FICTICIO,
        "documento__serv__locPrest__cLocPrestacao": IBGE_FICTICIO,
        f"{VALORES}__trib__totTrib": None,
        # Incidência em outro município que o da prestação: o pedido a declara, nada a presume (E311).
        f"{VALORES}__trib__tribMun__cLocIncid": INCIDENCIA,
    }
    return corpo_nacional(**{**base, **trocas})


def _cabecalho(tenant: dict[str, Any], ref: str | None = None) -> dict[str, str]:
    chave = {"Idempotency-Key": ref} if ref else {}
    return {"X-API-Key": tenant["api_key"], **chave}


async def emitir(cliente, tenant, pedido: dict[str, Any], rota: str = BASE):
    return await cliente.post(rota, json=pedido, headers=_cabecalho(tenant, pedido["referencia"]))


async def autorizada(cliente, tenant, **trocas: Any) -> dict[str, Any]:
    saida = await emitir(cliente, tenant, corpo(**trocas))
    assert saida.status_code == 201, saida.text
    assert saida.json()["estado"] == "autorizado", saida.text
    return saida.json()


async def ler(cliente, tenant, caminho: str, metodo: str = "get"):
    return await getattr(cliente, metodo)(f"{BASE}/{caminho}", headers=_cabecalho(tenant))


async def pedir(cliente, tenant, ref: str, *, idem: str = "evento-0001", **trocas: Any):
    pedido = {"tipo": "cancelamento", "idempotencia": idem, "dados": CANCELAR, **trocas}
    return await cliente.post(f"{BASE}/{ref}/eventos", json=pedido, headers=_cabecalho(tenant))


def rps_enviado(transporte, operacao: Operacao = Operacao.GERAR_NFSE, indice: int = -1):
    dados = dados_do_envio(transporte.envios[indice]["corpo"], operacao)
    return dados.find(f".//{N}InfDeclaracaoPrestacaoServico")


def substituicao_ok() -> bytes:
    return envelope_soap(Operacao.SUBSTITUIR_NFSE, retorno_substituicao())


def substituta(**trocas: Any) -> dict[str, Any]:
    pedido = corpo(**trocas)
    del pedido["ambiente"]
    return {**pedido, "codigo_cancelamento": "1"}


def lote(*itens: dict[str, Any], **trocas: Any) -> dict[str, Any]:
    documentos = list(itens) or [corpo(), corpo()]
    for item in documentos:
        item.pop("ambiente", None)
    return {
        "referencia": referencia(),
        "ambiente": "homologacao",
        "documentos": documentos,
        **trocas,
    }


# -------------------------------------------------------------------- emissão e tradução do corpo


async def test_onb_130_031_032_emite_pelo_municipio_com_prova_propria(
    cliente, prestador, transporte
) -> None:
    pedido = corpo()
    resposta_v2 = await emitir(cliente, prestador, pedido)
    assert resposta_v2.status_code == 201, resposta_v2.text
    doc = resposta_v2.json()
    assert (doc["estado"], doc["autoridade"], doc["ambiente"]) == (
        "autorizado",
        "prefeitura",
        "homologacao",
    )
    assert doc["prova"] == {
        "numero": NUMERO_NFSE,
        "codigo_verificacao": "AB12CD34",
        "data_emissao": "2026-12-10T14:30:00",
    }
    assert doc["numero"] == int(NUMERO_NFSE) and doc["chave"] is None
    assert doc["rps"] == {"numero": 1, "serie": SERIE, "tipo": 1}
    assert doc["leiaute"]["versao"] == "2.04" and doc["calculo"] == pedido["calculo"]
    assert (doc["rejeicao"], doc["substituicao"]) == (None, None)
    assert transporte.operacoes() == ["GerarNfse"]

    lida = await ler(cliente, prestador, pedido["referencia"])
    assert lida.json() == {**doc, "ja_existia": False}
    xml = await ler(cliente, prestador, f"{pedido['referencia']}/xml")
    assert xml.status_code == 200 and b"<CompNfse" in xml.content
    assert xml.headers["X-Sha256"] == hashlib.sha256(xml.content).hexdigest()
    pdf = await ler(cliente, prestador, f"{pedido['referencia']}/pdf")
    assert pdf.status_code == 409 and pdf.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
    assert pdf.json()["pendencia"].startswith("MODELO_DE_IMPRESSAO_MUNICIPAL")


async def test_onb_132_o_rps_sai_do_pedido_e_nao_da_configuracao(
    cliente, prestador, transporte, sessao_db
) -> None:
    """A configuração tem outro serviço, outro ISS e outra inscrição: nada disso entra no RPS."""
    await sessao_db.execute(
        update(TenantFiscalConfig).values(
            inscricao_municipal="99999",
            cnae_principal="6209100",
            extra={
                "incentivo_fiscal": True,
                "item_lista_servico": "17.01",
                "exigibilidade_iss": 3,
                "iss_retido": True,
                "c_trib_mun": "777",
            },
        )
    )
    await sessao_db.commit()
    await autorizada(
        cliente,
        prestador,
        dhEmi="2026-12-10T23:30:00-03:00",
        emitente__regTrib={"opSimpNac": "1", "regEspTrib": "6"},
        documento__dCompet="2026-11-28",
        documento__toma={
            "CNPJ": "11444777000161",
            "IM": "555",
            "xNome": "Cliente Ficticio Ltda",
            "fone": "6233334444",
            "email": "cliente@example.com",
            "end": {
                "endNac": {"cMun": "5208707", "CEP": "74000000"},
                "xLgr": "Rua das Flores",
                "nro": "10",
                "xCpl": "Sala 2",
                "xBairro": "Centro",
            },
        },
        documento__serv__cServ={
            "cTribNac": "010701",
            "cTribMun": "0107-12.A",
            "cNBS": "115021000",
            "xDescServ": "Suporte técnico",
        },
        documento__serv__infoCompl={"xInfComp": '{"contrato": "12"}'},
        documento__valores={
            "vServPrest": {"vServ_cents": 150000},
            "vDescCondIncond": {"vDescIncond_cents": 1000, "vDescCond_cents": 250},
            "trib": {
                "tribMun": {
                    "tribISSQN": "1",
                    "tpRetISSQN": "2",
                    "pAliq_ppm": 25000,
                    "cLocIncid": INCIDENCIA,
                },
                "tribFed": {"vRetCP_cents": 1100, "vRetIRRF_cents": 225, "vRetCSLL_cents": 150},
                "totTrib": {
                    "vTotTrib": {
                        "vTotTribFed_cents": 20001,
                        "vTotTribEst_cents": 0,
                        "vTotTribMun_cents": 3750,
                    }
                },
            },
        },
    )
    inf = rps_enviado(transporte)

    def texto(caminho: str) -> str | None:
        return inf.findtext("/".join(f"{N}{parte}" for parte in caminho.split("/")))

    assert {campo: texto(f"Servico/{campo}") for campo in ("IssRetido", "ResponsavelRetencao")} == {
        "IssRetido": "1",
        "ResponsavelRetencao": "1",
    }
    assert texto("Servico/ItemListaServico") == "01.07"
    assert texto("Servico/CodigoTributacaoMunicipio") == "0107-12.A"
    assert texto("Servico/CodigoNbs") == "115021000"
    assert texto("Servico/CodigoCnae") is None
    assert texto("Servico/Discriminacao") == "Suporte técnico"
    assert texto("Servico/ExigibilidadeISS") == "1"
    assert texto("Servico/MunicipioIncidencia") == INCIDENCIA
    assert (
        texto("Servico/CodigoMunicipio") == IBGE_FICTICIO
    )  # a incidência não é o local da prestação
    assert {
        campo: texto(f"Servico/Valores/{campo}")
        for campo in (
            "ValorServicos",
            "ValorInss",
            "ValorIr",
            "ValorCsll",
            "ValorPis",
            "ValTotTributos",
            "ValorIss",
            "Aliquota",
            "DescontoIncondicionado",
            "DescontoCondicionado",
        )
    } == {
        "ValorServicos": "1500.00",
        "ValorInss": "11.00",
        "ValorIr": "2.25",
        "ValorCsll": "1.50",
        "ValorPis": None,
        "ValTotTributos": "237.51",
        "ValorIss": None,
        "Aliquota": "2.50",
        "DescontoIncondicionado": "10.00",
        "DescontoCondicionado": "2.50",
    }
    assert texto("Competencia") == "2026-11-28" and texto("Rps/DataEmissao") == "2026-12-10"
    assert texto("Prestador/CpfCnpj/Cnpj") == CNPJ_PRESTADOR
    assert texto("Prestador/InscricaoMunicipal") == "12345"
    assert texto("TomadorServico/IdentificacaoTomador/InscricaoMunicipal") == "555"
    assert texto("TomadorServico/Endereco/Uf") == "GO"
    assert texto("TomadorServico/Endereco/Complemento") == "Sala 2"
    assert texto("TomadorServico/Contato/Telefone") == "6233334444"
    assert texto("TomadorServico/Contato/Email") == "cliente@example.com"
    assert texto("RegimeEspecialTributacao") == "3"  # sociedade de profissionais
    assert (texto("OptanteSimplesNacional"), texto("IncentivoFiscal")) == ("2", "1")
    assert texto("InformacoesComplementares") == '{"contrato": "12"}'


@pytest.mark.parametrize(
    ("municipal", "exigibilidade", "processo"),
    [
        ({"tribISSQN": "2"}, "5", None),
        ({"tribISSQN": "3"}, "4", None),
        ({"tribISSQN": "4"}, "2", None),
        ({"tribISSQN": "1", "exigSusp": {"tpSusp": "1", "nProcesso": "1" * 30}}, "6", "1" * 30),
        ({"tribISSQN": "1", "exigSusp": {"tpSusp": "2", "nProcesso": "2" * 30}}, "7", "2" * 30),
    ],
)
async def test_onb_132_exigibilidade_do_iss(
    cliente, prestador, transporte, municipal, exigibilidade, processo
) -> None:
    trocas = {
        f"{VALORES}__trib__tribMun": {**municipal, "tpRetISSQN": "1", "cLocIncid": INCIDENCIA}
    }
    await autorizada(cliente, prestador, documento__toma=None, **trocas)
    servico = rps_enviado(transporte).find(f"{N}Servico")
    assert servico.findtext(f"{N}ExigibilidadeISS") == exigibilidade
    assert servico.findtext(f"{N}MunicipioIncidencia") == INCIDENCIA
    assert servico.findtext(f"{N}NumeroProcesso") == processo
    assert servico.findtext(f"{N}IssRetido") == "2"


NAO_COMPORTA: list[tuple[dict[str, Any], str]] = [
    ({"emitente__xNome": "Empresa Ltda"}, "emitente.xNome"),
    ({"emitente__regTrib__regEspTrib": "4"}, "emitente.regTrib.regEspTrib"),
    ({"documento__interm": {"CPF": "11144477735"}}, "documento.interm.CPF"),
    ({"documento__indDest": "1"}, "documento.indDest"),
    ({"documento__tpEmit": "2"}, "documento.tpEmit"),
    ({"documento__cMotivoEmisTI": "1"}, "documento.cMotivoEmisTI"),
    ({"documento__serv__cServ__cIntContrib": "A1"}, "documento.serv.cServ.cIntContrib"),
    ({"documento__serv__obra": {"cObra": "1"}}, "documento.serv.obra.cObra"),
    (
        {"documento__serv__locPrest": {"cPaisPrestacao": "US"}},
        "documento.serv.locPrest.cPaisPrestacao",
    ),
    (
        {"documento__serv__locPrest__cLocPrestacao": "0000000"},
        "documento.serv.locPrest.cLocPrestacao",
    ),
    (
        {f"{VALORES}__vAjusteBC": {"vAjusteBCISSQN_cents": 100}},
        "documento.valores.vAjusteBC.vAjusteBCISSQN_cents",
    ),
    (
        {f"{VALORES}__trib__tribMun__BM": {"nBM": "1" * 14}},
        "documento.valores.trib.tribMun.BM.nBM",
    ),
    ({f"{VALORES}__trib__tribMun__tpRetISSQN": "3"}, "documento.valores.trib.tribMun.tpRetISSQN"),
    (
        {
            f"{VALORES}__trib__tribMun": {
                "tribISSQN": "4",
                "tpRetISSQN": "1",
                "exigSusp": {"tpSusp": "1", "nProcesso": "1" * 30},
            }
        },
        "documento.valores.trib.tribMun.exigSusp",
    ),
    (
        {f"{VALORES}__trib__tribFed": {"piscofins": {"CST": "01", "vPis_cents": 10}}},
        "documento.valores.trib.tribFed.piscofins.vPis_cents",
    ),
    (
        {f"{VALORES}__trib__totTrib": {"pTotTribSN_ppm": 60000}},
        "documento.valores.trib.totTrib.pTotTribSN_ppm",
    ),
    (
        {
            "documento__IBSCBS": {
                "cIndOp": "030101",
                "valores": {"trib": {"CST": "000", "cClassTrib": "000001"}},
            }
        },
        "documento.IBSCBS.cIndOp",
    ),
    ({"documento__toma": {"NIF": "X1", "xNome": "Foreign"}}, "documento.toma.NIF"),
    ({"documento__toma": {"CPF": "11144477735"}}, "documento.toma.xNome"),
    ({"documento__toma__xNome": "N" * 151}, "documento.toma.xNome"),
    (
        {"documento__toma": None, f"{VALORES}__trib__tribMun__tpRetISSQN": "2"},
        "documento.toma",
    ),
    (
        {
            "documento__toma__end": {
                "endNac": {"cMun": "9999999", "CEP": "74000000"},
                "xLgr": "Rua",
                "nro": "1",
                "xBairro": "Centro",
            }
        },
        "documento.toma.end.endNac.cMun",
    ),
]
_MUN = f"{VALORES}__trib__tribMun"
#: Recusas certas da tabela oficial de erros da ABRASF 2.04, conferidas antes do número (`_conferencias_da_tabela`).
DA_TABELA: list[tuple[dict[str, Any], str]] = [
    ({f"{_MUN}__cLocIncid": None}, "documento.valores.trib.tribMun.cLocIncid"),  # E311
    (
        {f"{_MUN}__exigSusp": {"tpSusp": "2", "nProcesso": "2" * 30}, f"{_MUN}__cLocIncid": None},
        "documento.valores.trib.tribMun.cLocIncid",
    ),
    ({f"{_MUN}__cLocIncid": "9999999"}, "documento.valores.trib.tribMun.cLocIncid"),
    ({"emitente__regTrib": {"opSimpNac": "3", "regEspTrib": "6"}}, "emitente.regTrib.regEspTrib"),
    ({"emitente__regTrib": {"opSimpNac": "2", "regEspTrib": "3"}}, "emitente.regTrib.regEspTrib"),
    (
        {"documento__serv__infoCompl": {"xInfComp": "Contrato 12"}},
        "documento.serv.infoCompl.xInfComp",
    ),
    ({"dhEmi": "2099-06-01T10:00:00-03:00"}, "dhEmi"),  # E16
    ({"documento__dCompet": "2099-08-01"}, "documento.dCompet"),  # E2
    (
        {f"{VALORES}__vDescCondIncond": {"vDescIncond_cents": 15000, "vDescCond_cents": 51}},
        "documento.valores.vDescCondIncond",
    ),  # E176
    (
        {
            f"{_MUN}": {"tribISSQN": "4", "tpRetISSQN": "2"},
            "documento__toma": {"CNPJ": "11444777000161", "xNome": "Cliente Ltda"},
        },
        "documento.valores.trib.tribMun.tpRetISSQN",
    ),  # E329
    (
        {
            f"{_MUN}__exigSusp": {"tpSusp": "1", "nProcesso": "1" * 30},
            f"{_MUN}__tpRetISSQN": "2",
            "documento__toma": {"CNPJ": "11444777000161", "xNome": "Cliente Ltda"},
        },
        "documento.valores.trib.tribMun.tpRetISSQN",
    ),
    (
        {"documento__toma": {"CPF": "11144477735", "xNome": "Maria"}, f"{_MUN}__tpRetISSQN": "2"},
        "documento.valores.trib.tribMun.tpRetISSQN",
    ),  # E177
    (
        {
            "documento__toma": {"CPF": "11144477735", "xNome": "Maria"},
            f"{VALORES}__trib__tribFed": {"vRetIRRF_cents": 150},
        },
        "documento.valores.trib.tribFed",
    ),
]


@pytest.mark.parametrize(
    ("trocas", "campo"), DA_TABELA, ids=[str(i) for i in range(len(DA_TABELA))]
)
async def test_onb_132_recusa_da_tabela_de_erros_antes_do_numero(
    cliente, prestador, transporte, sessao_db, trocas, campo
) -> None:
    recusa = await emitir(cliente, prestador, corpo(**trocas))
    assert (recusa.status_code, recusa.json()["codigo"]) == (422, "PEDIDO_INVALIDO"), recusa.text
    assert [d["campo"] for d in recusa.json()["detalhes"]] == [campo]
    assert transporte.envios == [] and await contar(Invoice) == 0 == await contar(DocumentoV2)
    assert await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps)) == 1


async def test_onb_132_no_limite_da_tabela_de_erros_o_rps_sai(
    cliente, prestador, transporte
) -> None:
    """Desconto igual ao serviço, competência no dia da emissão, retenção pelo tomador PJ e JSON em `xInfComp`."""
    hoje = hoje_em_brasilia()
    await autorizada(
        cliente,
        prestador,
        dhEmi=f"{hoje.isoformat()}T00:00:00-03:00",
        documento__dCompet=hoje.isoformat(),
        documento__serv__infoCompl={"xInfComp": "[1, 2]"},
        **{
            f"{VALORES}__vServPrest__vServ_cents": 15050,
            f"{VALORES}__vDescCondIncond": {"vDescIncond_cents": 15000, "vDescCond_cents": 50},
            f"{_MUN}__tribISSQN": "2",
            f"{_MUN}__cLocIncid": None,
        },
    )
    servico = rps_enviado(transporte).find(f"{N}Servico")
    assert servico.find(f"{N}MunicipioIncidencia") is None  # imunidade: E311 não pede


@pytest.mark.parametrize(("trocas", "campo"), NAO_COMPORTA, ids=[c for _, c in NAO_COMPORTA])
async def test_onb_132_o_que_o_rps_nao_comporta_e_recusado_pelo_nome(
    cliente, prestador, transporte, trocas, campo
) -> None:
    recusa = await emitir(cliente, prestador, corpo(**trocas))
    assert recusa.status_code == 422, recusa.text
    assert recusa.json()["codigo"] == "PEDIDO_INVALIDO"
    assert campo in [d["campo"] for d in recusa.json()["detalhes"]]
    assert transporte.envios == [] and await contar(Invoice) == 0 == await contar(DocumentoV2)


async def test_onb_132_total_nao_informado_e_aceito_sem_campo_no_rps(
    cliente, prestador, transporte
) -> None:
    await autorizada(cliente, prestador, **{f"{VALORES}__trib__totTrib": {"indTotTrib": "0"}})
    assert rps_enviado(transporte).find(f".//{N}ValTotTributos") is None


@pytest.mark.parametrize(
    ("trocas", "trecho"),
    [
        ({"emitente__CNPJ": "11444777000161"}, "emitente.CNPJ"),
        ({"emitente__regTrib__opSimpNac": "2"}, "opSimpNac"),
        ({"documento__serv__cServ__cTribNac": "990101"}, "ItemListaServico"),
    ],
)
async def test_onb_132_recusa_local_nao_gasta_numero_e_a_referencia_volta(
    cliente, prestador, transporte, sessao_db, trocas, trecho
) -> None:
    pedido = corpo(**trocas)
    recusa = await emitir(cliente, prestador, pedido)
    assert recusa.status_code == 422, recusa.text
    assert recusa.json()["codigo"] == "PEDIDO_INVALIDO" and trecho in recusa.json()["detail"]
    assert transporte.envios == [] and await contar(Invoice) == 0
    assert await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps)) == 1
    corrigido = {**corpo(), "referencia": pedido["referencia"]}
    assert (await emitir(cliente, prestador, corrigido)).status_code == 201


async def test_onb_132_simples_retroativo_sai_no_municipio(cliente, prestador, transporte) -> None:
    """ME/EPP com competência anterior a 11/2026: a rota ainda é a do município, e o RPS declara a opção."""
    await autorizada(
        cliente,
        prestador,
        emitente__regTrib={"opSimpNac": "3", "regEspTrib": "0"},
        documento__dCompet="2026-10-30",
    )
    assert rps_enviado(transporte).findtext(f"{N}OptanteSimplesNacional") == "1"
    # O optante informa 6, ME/EPP (tabela de erros ABRASF 2.04, E166).
    assert rps_enviado(transporte).findtext(f"{N}RegimeEspecialTributacao") == "6"


async def test_onb_132_incentivo_fiscal_nao_e_presumido(
    cliente, prestador, transporte, sessao_db
) -> None:
    await sessao_db.execute(update(TenantFiscalConfig).values(extra={}))
    await sessao_db.commit()
    recusa = await emitir(cliente, prestador, corpo())
    assert recusa.status_code == 422 and "incentivo_fiscal" in recusa.json()["detail"]


async def test_dado_do_tomador_recusado_nao_volta_na_mensagem(
    cliente, prestador, transporte
) -> None:
    recusa = await emitir(cliente, prestador, corpo(documento__toma__email="maria.sem.arroba"))
    assert recusa.status_code == 422, recusa.text
    assert "tomador_email" in recusa.text and "maria" not in recusa.text


# ------------------------------------------------------------------- município, escopo e ambiente


async def test_onb_080_133_municipio_sem_driver_antes_do_numero_e_do_certificado(
    cliente, prestador, transporte, sessao_db
) -> None:
    await remover_municipio(sessao_db, IBGE_FICTICIO)
    pedido = corpo()
    recusa = await emitir(cliente, prestador, pedido)
    assert recusa.status_code == 422, recusa.text
    assert recusa.json()["codigo"] == "MUNICIPIO_SEM_DRIVER"
    assert recusa.json()["pendencia"].startswith("CONTRATO_MUNICIPAL")
    assert "não repita" in recusa.json()["proxima_acao"]
    assert await contar(Invoice) == 0 and transporte.envios == []
    await registrar_municipio(sessao_db)
    assert (await emitir(cliente, prestador, pedido)).status_code == 201


async def test_onb_133_municipio_nacional_ou_sem_configuracao_nao_sai_daqui(
    cliente, prestador, transporte, sessao_db
) -> None:
    sem = await emitir(cliente, prestador, corpo(documento__cLocEmi="5208707"))
    assert sem.status_code == 422 and "config-fiscal" in sem.json()["detail"]
    await sessao_db.execute(update(TenantFiscalConfig).values(aderente_confirmado_em=None))
    await sessao_db.commit()
    indefinida = await emitir(cliente, prestador, corpo())
    assert indefinida.json()["codigo"] == "NFSE_ROTA_INDEFINIDA", indefinida.text
    await gravar(
        "UPDATE tenant_fiscal_configs SET aderente_emissor_nacional = true, aderente_confirmado_em = now()"
    )
    nacional = await emitir(cliente, prestador, corpo())
    assert nacional.json()["codigo"] == "PEDIDO_INVALIDO"
    assert "/v2/nfse-nacional/documentos" in nacional.json()["detail"]
    assert transporte.envios == []


async def test_onb_071_074_106_escopo_producao_e_outro_tenant(
    cliente, prestador, transporte, sessao_db
) -> None:
    doc = await autorizada(cliente, prestador)
    ref = doc["referencia"]
    vizinho = await tenant_com_escopo(cliente)
    outro = {"api_key": vizinho["cabecalho"]["X-API-Key"]}
    for caminho in ("", "/xml", "/pdf", "/eventos", "/eventos/cancelamento/1/xml"):
        assert (await ler(cliente, outro, f"{ref}{caminho}")).status_code == 404, caminho
    assert (await ler(cliente, outro, f"{ref}/reconsultar", "post")).status_code == 404
    assert (await pedir(cliente, outro, ref)).status_code == 404
    troca = await emitir(cliente, outro, substituta(), f"{BASE}/{ref}/substituicao")
    assert troca.status_code == 404

    producao = corpo(ambiente="producao")
    recusa = await emitir(cliente, prestador, producao)
    assert recusa.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    await sessao_db.execute(
        update(Tenant).values(
            producao_modelos=["nfse-municipal"],
            api_key_escopos=["leitura", "emissao", "producao"],
        )
    )
    await sessao_db.commit()
    travada = await emitir(cliente, prestador, producao)
    assert travada.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
    await sessao_db.execute(update(Tenant).values(api_key_escopos=["leitura"]))
    await sessao_db.commit()
    sem_escopo = await emitir(cliente, prestador, corpo())
    assert sem_escopo.status_code == 403, sem_escopo.text
    assert transporte.operacoes() == ["GerarNfse"]


async def test_cota_depois_da_repeticao(cliente, prestador, transporte, app_teste) -> None:
    cota = EmissaoCota.padrao(limite=1)
    app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota
    pedido = corpo()
    assert (await emitir(cliente, prestador, pedido)).status_code == 201
    assert (await emitir(cliente, prestador, corpo())).json()["codigo"] == "COTA_EXCEDIDA"
    assert (await emitir(cliente, prestador, pedido)).status_code == 200


# ---------------------------------------------------------- idempotência, rejeição e desfecho incerto


async def test_onb_021_repeticao_conflito_e_simultaneas(cliente, prestador, transporte) -> None:
    entrou, soltar = asyncio.Event(), asyncio.Event()

    async def espera() -> None:
        entrou.set()
        await soltar.wait()

    transporte.segurar("GerarNfse", espera)
    pedido = corpo()
    primeira = asyncio.create_task(emitir(cliente, prestador, pedido))
    async with asyncio.timeout(60):
        await entrou.wait()
    segunda = await emitir(cliente, prestador, pedido)
    soltar.set()
    assert (segunda.status_code, segunda.json()["estado"]) == (200, "processando")
    assert (await primeira).json()["estado"] == "autorizado"

    repetida = await emitir(cliente, prestador, pedido)
    assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
    outro = {**corpo(), "referencia": pedido["referencia"]}
    conflito = await emitir(cliente, prestador, outro)
    assert conflito.status_code == 409 and conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    divergente = await cliente.post(BASE, json=pedido, headers=_cabecalho(prestador, referencia()))
    assert divergente.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"
    assert transporte.operacoes() == ["GerarNfse"]


async def test_onb_033_rejeicao_literal_e_tentativa_nova(cliente, prestador, transporte) -> None:
    transporte.respostas["GerarNfse"] = [gerar_recusado("E160", "E10"), gerar_ok(rps=2)]
    pedido = corpo()
    doc = (await emitir(cliente, prestador, pedido)).json()
    assert doc["estado"] == "rejeitado"
    assert doc["rejeicao"] == {"cStat": "E160", "xMotivo": "Mensagem do código E160"}
    assert (await ler(cliente, prestador, f"{pedido['referencia']}/xml")).status_code == 409
    nova = await autorizada(cliente, prestador, substitui_referencia=pedido["referencia"])
    assert nova["rps"]["numero"] == 2 and nova["substitui_referencia"] == pedido["referencia"]
    for anterior in (pedido["referencia"], nova["referencia"]):
        recusada = await emitir(cliente, prestador, corpo(substitui_referencia=anterior))
        assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"


async def test_onb_030_sem_resposta_e_incerto_e_a_reconsulta_acha_a_nota(
    cliente, prestador, transporte
) -> None:
    transporte.respostas["GerarNfse"] = [ErroTransporteAbrasf("queda")]
    pedido = corpo()
    ref = pedido["referencia"]
    caiu = await emitir(cliente, prestador, pedido)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT", caiu.text
    assert caiu.json()["pode_ter_sido_processada"] is True and "município" in caiu.json()["detail"]
    assert (await ler(cliente, prestador, ref)).json()["estado"] == "situacao_incerta"
    pendentes = await cliente.get("/v2/pendentes", headers=_cabecalho(prestador))
    assert [(p["modelo"], p["estado"]) for p in pendentes.json()["itens"]] == [
        ("nfse-municipal", "situacao_incerta")
    ]
    assert (await ler(cliente, prestador, f"{ref}/reconsultar", "post")).json()["estado"] == (
        "situacao_incerta"
    )
    transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
    achada = (await ler(cliente, prestador, f"{ref}/reconsultar", "post")).json()
    assert achada["estado"] == "autorizado" and achada["prova"]["numero"] == NUMERO_NFSE
    assert transporte.operacoes().count("GerarNfse") == 1
    consultas = len(transporte.envios)
    await ler(cliente, prestador, f"{ref}/reconsultar", "post")
    assert len(transporte.envios) == consultas  # estado final não pergunta de novo


async def test_onb_031_prova_incompleta_nao_e_autorizado(cliente, prestador, transporte) -> None:
    ref = (await autorizada(cliente, prestador))["referencia"]
    for tag in ("CodigoVerificacao", "DataEmissao", "InfNfse"):
        await gravar(
            f"UPDATE fiscal_documents SET xml_autorizado = replace(xml_autorizado, '{tag}>', '{tag}X>')"
            if tag != "InfNfse"
            else "UPDATE fiscal_documents SET xml_autorizado = '<CompNfse/>'"
        )
        doc = (await ler(cliente, prestador, ref)).json()
        assert doc["estado"] == "situacao_incerta", tag
        await gravar(
            f"UPDATE fiscal_documents SET xml_autorizado = replace(xml_autorizado, '{tag}X>', '{tag}>')"
        )
    assert doc["prova"] == {"numero": None, "codigo_verificacao": None, "data_emissao": None}
    assert (await ler(cliente, prestador, f"{ref}/xml")).status_code == 409


def _nao_existe() -> bytes:
    return envelope_soap(
        Operacao.CONSULTAR_NFSE_POR_RPS, resposta("ConsultarNfseRpsResposta", lista_erros("E4"))
    )


async def test_onb_021_rps_que_nao_consta_encerra_so_depois_da_janela(
    cliente, prestador, transporte
) -> None:
    transporte.respostas["GerarNfse"] = [ErroTransporteAbrasf("queda")]
    transporte.respostas["ConsultarNfsePorRps"] = [_nao_existe()]
    pedido = corpo()
    ref = pedido["referencia"]
    assert (await emitir(cliente, prestador, pedido)).status_code == 504
    cedo = await ler(cliente, prestador, f"{ref}/reconsultar", "post")
    assert cedo.json()["estado"] == "situacao_incerta"
    await gravar("UPDATE invoice_events SET created_at = created_at - interval '11 minutes'")
    depois = (await ler(cliente, prestador, f"{ref}/reconsultar", "post")).json()
    assert depois["estado"] == "erro_envio"
    assert depois["rejeicao"]["xMotivo"] == "o município não tem nota para o RPS desta tentativa"
    transporte.respostas["GerarNfse"] = [gerar_ok(rps=2)]
    assert (await autorizada(cliente, prestador, substitui_referencia=ref))["rps"]["numero"] == 2


async def test_onb_072_certificado_que_nao_abre_para_a_conexao(
    cliente, prestador, transporte
) -> None:
    transporte.respostas["GerarNfse"] = [ErroCertificado("certificado vencido")]
    pedido = corpo()
    caiu = await emitir(cliente, prestador, pedido)
    assert caiu.status_code < 500, caiu.text
    doc = (await ler(cliente, prestador, pedido["referencia"])).json()
    assert doc["estado"] == "erro_envio" and doc["sequencia_aviso"] == 1


async def test_onb_060_aviso_com_corpo_minimo(cliente, prestador, transporte, monkeypatch) -> None:
    from app.webhooks import service

    avisos: list[tuple[str, dict[str, Any]]] = []

    async def enfileirar(_db, _tenant, *, tipo_evento, payload, **_extra):
        avisos.append((tipo_evento, payload))

    monkeypatch.setattr(service, "enfileirar", enfileirar)
    doc = await autorizada(cliente, prestador)
    do_v2 = [p for tipo, p in avisos if tipo == "documento.estado_alterado"]
    assert [(p["modelo"], p["estado"], p["sequencia_aviso"]) for p in do_v2] == [
        ("nfse-municipal", "autorizado", 1)
    ]
    assert do_v2[0]["referencia"] == doc["referencia"]
    assert set(do_v2[0]) == {"modelo", "referencia", "estado", "sequencia_aviso", "ocorrido_em"}
    # ONB-060/126: um aviso só, o do contrato v2; o `nfse.autorizada` da v1 não sai para a fatura do v2.
    assert [tipo for tipo, _ in avisos] == ["documento.estado_alterado"]


async def test_circuito_aberto_nao_envia_e_devolve_a_referencia(
    cliente, prestador, transporte, monkeypatch
) -> None:
    from app.core.circuit import CircuitoAberto

    async def aberto(*_a: Any, **_k: Any) -> None:
        raise CircuitoAberto(30.0)

    monkeypatch.setattr(emissoes, "emitir_com_circuito", aberto)
    recusa = await emitir(cliente, prestador, corpo())
    assert recusa.status_code == 504, recusa.text
    assert recusa.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert recusa.json()["pode_ter_sido_processada"] is False
    assert await contar(DocumentoV2) == 0 and transporte.envios == []


# ------------------------------------------------------------------------------- cancelamento


async def test_onb_040_052_cancela_com_o_xml_do_municipio(cliente, prestador, transporte) -> None:
    ref = (await autorizada(cliente, prestador))["referencia"]
    cancelada = await pedir(cliente, prestador, ref)
    assert cancelada.status_code == 201, cancelada.text
    evento = cancelada.json()
    assert (evento["estado"], evento["sequencia"]) == ("registrado", 1)
    assert evento["prova_evento"]["dhRegEvento"] == "2026-12-10T15:00:00"
    assert (await ler(cliente, prestador, ref)).json()["estado"] == "cancelado"
    xml = await ler(cliente, prestador, f"{ref}/eventos/cancelamento/1/xml")
    assert xml.status_code == 200 and b"NfseCancelamento" in xml.content
    assert xml.headers["X-Sha256"] == hashlib.sha256(xml.content).hexdigest()
    repetida = await pedir(cliente, prestador, ref)
    assert (repetida.status_code, repetida.json()["ja_existia"]) == (200, True)
    lista = (await ler(cliente, prestador, f"{ref}/eventos")).json()
    assert [(e["tipo"], e["estado"]) for e in lista] == [("cancelamento", "registrado")]
    outra = await pedir(cliente, prestador, ref, idem="evento-0002")
    assert outra.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert transporte.operacoes() == ["GerarNfse", "CancelarNfse"]


async def test_onb_040_recusas_do_cancelamento(cliente, prestador, transporte, sessao_db) -> None:
    ref = (await autorizada(cliente, prestador))["referencia"]
    motivo = await pedir(cliente, prestador, ref, dados={**CANCELAR, "c_motivo": "9"})
    assert motivo.status_code == 422 and "tsCodigoCancelamentoNfse" in motivo.text
    inexistente = await pedir(cliente, prestador, ref, tipo="confirmacao_prestador")
    assert inexistente.json()["codigo"] == "EVENTO_INEXISTENTE_NO_MODELO"
    await remover_municipio(sessao_db, IBGE_FICTICIO)
    sem = await pedir(cliente, prestador, ref)
    assert sem.json()["codigo"] == "MUNICIPIO_SEM_DRIVER", sem.text
    assert await contar(EventoV2) == 0
    await registrar_municipio(sessao_db)
    transporte.respostas["CancelarNfse"] = [cancelamento_recusado()]
    rejeitado = (await pedir(cliente, prestador, ref)).json()
    assert rejeitado["estado"] == "rejeitado" and rejeitado["rejeicao"]["cStat"] == "E79"
    assert (await ler(cliente, prestador, ref)).json()["estado"] == "autorizado"


async def test_onb_040_cancelamento_incerto_e_decidido_pela_nota(
    cliente, prestador, transporte, sessao_db
) -> None:
    ref = (await autorizada(cliente, prestador))["referencia"]
    transporte.respostas["CancelarNfse"] = [ErroTransporteAbrasf("queda")]
    caiu = await pedir(cliente, prestador, ref)
    assert caiu.status_code == 504 and "município" in caiu.json()["detail"], caiu.text
    rota = f"{ref}/eventos/evento-0001/reconsultar"

    async def estado() -> str:
        lido = await ler(cliente, prestador, rota, "post")
        assert lido.status_code == 200, lido.text
        return lido.json()["estado"]

    # Sem nota na resposta nada se conclui, nem depois da janela.
    await gravar("UPDATE eventos_v2 SET created_at = created_at - interval '11 minutes'")
    await gravar("UPDATE invoice_events SET created_at = created_at - interval '11 minutes'")
    assert await estado() == "situacao_incerta"
    transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok("2026000099")]
    assert await estado() == "situacao_incerta"  # nota de outro número não prova nada

    await remover_municipio(sessao_db, IBGE_FICTICIO)
    sem = await ler(cliente, prestador, rota, "post")
    assert sem.json()["codigo"] == "MUNICIPIO_SEM_DRIVER"
    await registrar_municipio(sessao_db)

    transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
    assert await estado() == "nao_registrado"  # a nota está ativa, e o envio já terminou
    transporte.respostas["CancelarNfse"] = [cancelamento_ok()]
    de_novo = await pedir(cliente, prestador, ref)
    assert de_novo.json()["estado"] == "registrado", de_novo.text


async def test_onb_040_cancelamento_incerto_que_valeu(cliente, prestador, transporte) -> None:
    ref = (await autorizada(cliente, prestador))["referencia"]
    transporte.respostas["CancelarNfse"] = [ErroTransporteAbrasf("queda")]
    assert (await pedir(cliente, prestador, ref)).status_code == 504
    transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(cancelada=True)]
    rota = f"{ref}/eventos/evento-0001/reconsultar"
    achado = (await ler(cliente, prestador, rota, "post")).json()
    assert achado["estado"] == "registrado"
    assert (await ler(cliente, prestador, ref)).json()["estado"] == "cancelado"
    # A consulta prova o estado da nota, e não devolve o XML do pedido.
    assert (await ler(cliente, prestador, f"{ref}/eventos/cancelamento/1/xml")).status_code == 409
    assert transporte.operacoes().count("CancelarNfse") == 1


@pytest.mark.parametrize("status", ["cancelled", "authorized"])
async def test_cancelamento_gravado_por_outro_caminho_durante_a_reconsulta(
    cliente, prestador, transporte, status
) -> None:
    """Enquanto o município responde, a v1 grava o cancelamento, ou a substituta cancela a nota."""
    ref = (await autorizada(cliente, prestador))["referencia"]
    transporte.respostas["CancelarNfse"] = [ErroTransporteAbrasf("queda")]
    assert (await pedir(cliente, prestador, ref)).status_code == 504
    transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(cancelada=True)]

    async def no_meio() -> None:
        if status == "cancelled":
            await gravar("UPDATE invoices SET status = 'cancelled'")
        else:
            await gravar(
                "INSERT INTO invoice_events (id, tenant_id, invoice_id, tipo, sequencia, status, created_at) "
                "SELECT gen_random_uuid(), tenant_id, id, 'cancelamento', 1, 'registrado', now() FROM invoices"
            )

    transporte.segurar("ConsultarNfsePorRps", no_meio)
    rota = f"{ref}/eventos/evento-0001/reconsultar"
    lido = (await ler(cliente, prestador, rota, "post")).json()
    esperado = "situacao_incerta" if status == "cancelled" else "registrado"
    assert lido["estado"] == esperado
    if status == "authorized":
        # Já registrado na trilha: a reconsulta nem precisa do município.
        await gravar("UPDATE eventos_v2 SET estado = 'situacao_incerta'")
        feitas = len(transporte.envios)
        assert (await ler(cliente, prestador, rota, "post")).json()["estado"] == "registrado"
        assert len(transporte.envios) == feitas


# ------------------------------------------------------------------------------- substituição


async def test_onb_132_substitui_com_o_vinculo_nas_duas_pontas(
    cliente, prestador, transporte
) -> None:
    antiga = (await autorizada(cliente, prestador))["referencia"]
    transporte.respostas["SubstituirNfse"] = [substituicao_ok()]
    pedido = substituta(**{f"{VALORES}__vServPrest__vServ_cents": 99900})
    rota = f"{BASE}/{antiga}/substituicao"
    nova = await emitir(cliente, prestador, pedido, rota)
    assert nova.status_code == 201, nova.text
    doc = nova.json()
    assert (doc["estado"], doc["prova"]["numero"]) == ("autorizado", "2026000002")
    assert doc["substituicao"] == {
        "substitui_referencia": antiga,
        "substituida_por_referencia": None,
        "situacao": "substituida",
    }
    enviado = rps_enviado(transporte, Operacao.SUBSTITUIR_NFSE)
    assert enviado.findtext(f".//{N}ValorServicos") == "999.00"
    original = (await ler(cliente, prestador, antiga)).json()
    assert original["estado"] == "cancelado" and original["sequencia_aviso"] == 2
    assert original["substituicao"]["substituida_por_referencia"] == pedido["referencia"]

    repetida = await emitir(cliente, prestador, pedido, rota)
    assert (repetida.status_code, repetida.json()["ja_existia"]) == (200, True)
    conflito = await emitir(cliente, prestador, {**pedido, "codigo_cancelamento": "2"}, rota)
    assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    outra = await emitir(cliente, prestador, substituta(), rota)
    assert outra.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    # O mesmo corpo para outra nota é outro pedido, nunca a substituta da primeira.
    alheia = await emitir(cliente, prestador, pedido, f"{BASE}/{pedido['referencia']}/substituicao")
    assert alheia.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert transporte.operacoes() == ["GerarNfse", "SubstituirNfse"]


async def test_pedido_gravado_antes_do_e311_repete_sem_reenviar(
    cliente, prestador, transporte, monkeypatch
) -> None:
    """Pedido aceito antes da conferência do E311, sem `cLocIncid`: a repetição devolve o gravado, sem recusar."""
    pedido = corpo(**{f"{_MUN}__cLocIncid": None})
    monkeypatch.setattr(nfse_municipal, "_conferencias_da_tabela", lambda _pedido: [])
    assert (await emitir(cliente, prestador, pedido)).status_code == 201
    monkeypatch.undo()
    repetido = await emitir(cliente, prestador, pedido)
    assert (repetido.status_code, repetido.json()["ja_existia"]) == (200, True), repetido.text
    assert transporte.operacoes() == ["GerarNfse"]
    novo = await emitir(cliente, prestador, {**pedido, "referencia": referencia()})
    assert novo.json()["detalhes"][0]["campo"] == "documento.valores.trib.tribMun.cLocIncid"


@pytest.mark.parametrize("codigo", ["3", "5"])
async def test_onb_132_codigo_de_cancelamento_da_prefeitura_e_recusado(
    cliente, prestador, transporte, codigo
) -> None:
    """3 (erro de assinatura) e 5 (erro de processamento) são de uso restrito da prefeitura (manual, p. 33)."""
    antiga = (await autorizada(cliente, prestador))["referencia"]
    troca = await emitir(
        cliente,
        prestador,
        {**substituta(), "codigo_cancelamento": codigo},
        f"{BASE}/{antiga}/substituicao",
    )
    assert troca.status_code == 422, troca.text
    evento = await pedir(cliente, prestador, antiga, dados={**CANCELAR, "c_motivo": codigo})
    assert evento.status_code == 422 and "tsCodigoCancelamentoNfse" in evento.text
    assert transporte.operacoes() == ["GerarNfse"] and await contar(EventoV2) == 0


async def test_onb_132_substituicao_recusada_deixa_a_antiga(
    cliente, prestador, transporte, sessao_db
) -> None:
    antiga = (await autorizada(cliente, prestador))["referencia"]
    rota = f"{BASE}/{antiga}/substituicao"
    municipio = await emitir(cliente, prestador, substituta(documento__cLocEmi="5208707"), rota)
    assert municipio.json()["detalhes"] == [
        {"campo": "documento.cLocEmi", "esperado": IBGE_FICTICIO}
    ]
    await remover_municipio(sessao_db, IBGE_FICTICIO)
    sem = await emitir(cliente, prestador, substituta(), rota)
    assert sem.json()["codigo"] == "MUNICIPIO_SEM_DRIVER" and await contar(DocumentoV2) == 1
    await registrar_municipio(sessao_db)
    transporte.respostas["SubstituirNfse"] = [
        envelope_soap(
            Operacao.SUBSTITUIR_NFSE, resposta("SubstituirNfseResposta", lista_erros("E79"))
        )
    ]
    doc = (await emitir(cliente, prestador, substituta(), rota)).json()
    assert doc["estado"] == "rejeitado" and doc["rejeicao"]["cStat"] == "E79"
    assert (await ler(cliente, prestador, antiga)).json()["estado"] == "autorizado"


async def test_onb_132_troca_a_confirmar_e_resolvida_pela_reconsulta(
    cliente, prestador, transporte
) -> None:
    """Sem resposta, a nota nova é achada pela consulta; a antiga só cancela com a prova dela."""
    antiga = (await autorizada(cliente, prestador))["referencia"]
    transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("queda")]
    transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok("2026000002", rps=2), consulta_ok()]
    pedido = substituta()
    nova = await emitir(cliente, prestador, pedido, f"{BASE}/{antiga}/substituicao")
    assert nova.status_code == 201, nova.text
    assert nova.json()["substituicao"]["situacao"] == "a_confirmar"
    assert (await ler(cliente, prestador, antiga)).json()["estado"] == "autorizado"
    transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(cancelada=True)]
    rota = f"{pedido['referencia']}/reconsultar"
    resolvida = (await ler(cliente, prestador, rota, "post")).json()
    assert resolvida["substituicao"]["situacao"] == "substituida"
    assert (await ler(cliente, prestador, antiga)).json()["estado"] == "cancelado"


async def test_onb_030_substituta_incerta_e_concluida_pela_reconsulta(
    cliente, prestador, transporte, sessao_db
) -> None:
    antiga = (await autorizada(cliente, prestador))["referencia"]
    transporte.respostas["SubstituirNfse"] = [ErroTransporteAbrasf("queda")]
    pedido = substituta()
    caiu = await emitir(cliente, prestador, pedido, f"{BASE}/{antiga}/substituicao")
    assert caiu.status_code == 504, caiu.text
    rota = f"{pedido['referencia']}/reconsultar"
    await remover_municipio(sessao_db, IBGE_FICTICIO)
    assert (await ler(cliente, prestador, rota, "post")).json()["codigo"] == "MUNICIPIO_SEM_DRIVER"
    await registrar_municipio(sessao_db)
    transporte.respostas["ConsultarNfsePorRps"] = [
        consulta_ok("2026000002", rps=2),
        consulta_ok(cancelada=True),
    ]
    assert (await ler(cliente, prestador, rota, "post")).json()["estado"] == "autorizado"
    original = (await ler(cliente, prestador, antiga)).json()
    assert original["estado"] == "cancelado" and original["sequencia_aviso"] == 2


# --------------------------------------------------------------------------------------- lote


async def _lote(cliente, tenant, caminho: str, metodo: str = "get"):
    return await getattr(cliente, metodo)(f"{LOTES}/{caminho}", headers=_cabecalho(tenant))


async def test_onb_132_lote_assincrono_ate_as_notas(cliente, prestador, transporte) -> None:
    transporte.respostas["RecepcionarLoteRps"] = [recepcao_ok()]
    transporte.respostas["ConsultarLoteRps"] = [consulta_lote(2), lote_processado(2, 1)]
    pedido = lote(corpo(), corpo(documento__serv__cServ__xDescServ="Outro serviço"))
    enviado = await emitir(cliente, prestador, pedido, LOTES)
    assert enviado.status_code == 201, enviado.text
    corpo_lote = enviado.json()
    assert (corpo_lote["estado"], corpo_lote["protocolo"]) == ("processando", "PROTO-0001")
    refs = [item["referencia"] for item in pedido["documentos"]]
    assert [d["referencia"] for d in corpo_lote["documentos"]] == refs
    assert {d["estado"] for d in corpo_lote["documentos"]} == {"processando"}
    descricoes = [
        n.text
        for n in dados_do_envio(transporte.envios[0]["corpo"], Operacao.RECEPCIONAR_LOTE_RPS).iter(
            f"{N}Discriminacao"
        )
    ]
    assert descricoes == ["Corte e barba", "Outro serviço"]

    repetido = await emitir(cliente, prestador, pedido, LOTES)
    assert (repetido.status_code, repetido.json()["ja_existia"]) == (200, True)
    outro = {**pedido, "documentos": pedido["documentos"][:1]}
    conflito = await emitir(cliente, prestador, outro, LOTES)
    assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"

    # O item é perguntado pelo lote: o RPS ainda não convertido não é "não existe", nem depois da janela.
    await gravar("UPDATE invoice_events SET created_at = created_at - interval '11 minutes'")
    ainda = (await ler(cliente, prestador, f"{refs[0]}/reconsultar", "post")).json()
    assert ainda["estado"] == "situacao_incerta" and "ConsultarNfsePorRps" not in (
        transporte.operacoes()
    )
    pronto = await _lote(cliente, prestador, f"{pedido['referencia']}/reconsultar", "post")
    assert pronto.status_code == 200, pronto.text
    assert pronto.json()["estado"] == "processado"
    assert [d["estado"] for d in pronto.json()["documentos"]] == ["autorizado"] * 2
    assert [d["prova"]["numero"] for d in pronto.json()["documentos"]] == [
        "2026000001",
        "2026000002",
    ]
    lido = (await _lote(cliente, prestador, pedido["referencia"])).json()
    assert lido == pronto.json()
    vizinho = await tenant_com_escopo(cliente)
    outro_tenant = {"api_key": vizinho["cabecalho"]["X-API-Key"]}
    assert (await _lote(cliente, outro_tenant, pedido["referencia"])).status_code == 404


async def test_onb_033_132_lote_com_erro_rejeita_todos_com_a_mensagem(
    cliente, prestador, transporte
) -> None:
    transporte.respostas["RecepcionarLoteRps"] = [recepcao_ok()]
    transporte.respostas["ConsultarLoteRps"] = [lote_com_erro((2, "E160"))]
    pedido = lote()
    await emitir(cliente, prestador, pedido, LOTES)
    lido = (await _lote(cliente, prestador, f"{pedido['referencia']}/reconsultar", "post")).json()
    assert lido["estado"] == "rejeitado" and lido["situacao_municipio"] == "3"
    assert [d["estado"] for d in lido["documentos"]] == ["rejeitado"] * 2
    assert {d["rejeicao"]["cStat"] for d in lido["documentos"]} == {"E160"}
    assert {d["sequencia_aviso"] for d in lido["documentos"]} == {1}


async def test_onb_132_lote_sincrono_e_sem_resposta(cliente, prestador, transporte) -> None:
    transporte.respostas["RecepcionarLoteRpsSincrono"] = [
        lote_sincrono_ok(1, 2),
        ErroTransporteAbrasf("queda"),
    ]
    feito = await emitir(cliente, prestador, lote(sincrono=True), LOTES)
    assert feito.json()["estado"] == "processado", feito.text
    pedido = lote(sincrono=True)
    incerto = await emitir(cliente, prestador, pedido, LOTES)
    assert (incerto.status_code, incerto.json()["estado"]) == (201, "situacao_incerta")
    assert {d["estado"] for d in incerto.json()["documentos"]} == {"situacao_incerta"}


async def test_onb_132_lote_recusado_inteiro_sem_enviar(
    cliente, prestador, transporte, sessao_db
) -> None:
    repetida = corpo()
    ruim = lote(
        repetida,
        {**corpo(documento__cLocEmi="5208707"), "referencia": repetida["referencia"]},
        corpo(emitente__IM="777", documento__indDest="1"),
    )
    recusa = await emitir(cliente, prestador, ruim, LOTES)
    assert recusa.status_code == 422, recusa.text
    assert [d["campo"] for d in recusa.json()["detalhes"]] == [
        "documentos",
        "documentos.1.documento.cLocEmi",
        "documentos.2.emitente",
        "documentos.2.documento.indDest",
    ]
    divergente = await cliente.post(LOTES, json=lote(), headers=_cabecalho(prestador, referencia()))
    assert divergente.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"
    fora = await emitir(cliente, prestador, lote(corpo(emitente__CNPJ="11444777000161")), LOTES)
    assert fora.status_code == 422 and fora.json()["codigo"] == "PEDIDO_INVALIDO", fora.text
    usada = (await autorizada(cliente, prestador))["referencia"]
    conflito = await emitir(cliente, prestador, lote({**corpo(), "referencia": usada}), LOTES)
    assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    await remover_municipio(sessao_db, IBGE_FICTICIO)
    sem = await emitir(cliente, prestador, lote(), LOTES)
    assert sem.json()["codigo"] == "MUNICIPIO_SEM_DRIVER"
    assert transporte.operacoes() == ["GerarNfse"] and await contar(Invoice) == 1


async def test_cada_rps_do_lote_conta_na_cota(cliente, prestador, transporte, app_teste) -> None:
    cota = EmissaoCota.padrao(limite=2)
    app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota
    cheio = await emitir(cliente, prestador, lote(corpo(), corpo(), corpo()), LOTES)
    assert cheio.json()["codigo"] == "COTA_EXCEDIDA"
    assert transporte.envios == [] and await contar(DocumentoV2) == 0


async def test_recusa_do_municipio_nao_gasta_cota(
    cliente, prestador, transporte, app_teste, sessao_db
) -> None:
    cota = EmissaoCota.padrao(limite=2)
    app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota
    await remover_municipio(sessao_db, IBGE_FICTICIO)
    sem_driver = await emitir(cliente, prestador, lote(corpo(), corpo()), LOTES)
    assert sem_driver.json()["codigo"] == "MUNICIPIO_SEM_DRIVER", sem_driver.text
    assert (await emitir(cliente, prestador, corpo())).json()["codigo"] == "MUNICIPIO_SEM_DRIVER"
    await registrar_municipio(sessao_db)
    await autorizada(cliente, prestador)
    transporte.respostas["GerarNfse"] = [gerar_ok("2026000002", rps=2)]
    await autorizada(cliente, prestador)


async def test_onb_072_lote_com_a1_que_nao_abre(cliente, prestador, transporte) -> None:
    transporte.respostas["RecepcionarLoteRps"] = [ErroCertificado("certificado vencido")]
    pedido = lote()
    caiu = await emitir(cliente, prestador, pedido, LOTES)
    assert 400 <= caiu.status_code < 500, caiu.text
    lido = (await _lote(cliente, prestador, pedido["referencia"])).json()
    assert lido["estado"] == "rejeitado"
    assert {d["estado"] for d in lido["documentos"]} == {"erro_envio"}


async def test_lote_sem_registro_do_municipio_na_reconsulta(
    cliente, prestador, transporte, sessao_db
) -> None:
    transporte.respostas["RecepcionarLoteRps"] = [recepcao_ok()]
    pedido = lote()
    await emitir(cliente, prestador, pedido, LOTES)
    await remover_municipio(sessao_db, IBGE_FICTICIO)
    sem = await _lote(cliente, prestador, f"{pedido['referencia']}/reconsultar", "post")
    assert sem.json()["codigo"] == "MUNICIPIO_SEM_DRIVER"


# -------------------------------------------------------------------------- simulação e série


async def test_onb_070_simulacao_percorre_emissao_lote_troca_e_cancelamento(
    cliente, sessao_db, transporte
) -> None:
    tenant = await _tenant(cliente, sessao_db, FORTALEZA)
    local = {
        "ambiente": "simulacao",
        "documento__cLocEmi": FORTALEZA,
        "documento__serv__locPrest__cLocPrestacao": FORTALEZA,
    }
    try:
        sem = await emitir(cliente, tenant, corpo(**local))
        assert sem.json()["codigo"] == "MUNICIPIO_SEM_DRIVER"  # a simulação não inventa o caminho
        await registrar_municipio(sessao_db, FORTALEZA)
        doc = await autorizada(cliente, tenant, **local)
        assert (doc["autoridade"], doc["prova"]["codigo_verificacao"]) == ("simulador", "SIMULACAO")
        assert doc["prova"]["numero"].startswith("9")

        troca = await emitir(
            cliente, tenant, substituta(**local), f"{BASE}/{doc['referencia']}/substituicao"
        )
        assert troca.json()["estado"] == "autorizado", troca.text
        assert (await ler(cliente, tenant, doc["referencia"])).json()["estado"] == "cancelado"
        assert (await pedir(cliente, tenant, troca.json()["referencia"])).json()["estado"] == (
            "registrado"
        )

        itens = (corpo(**local), corpo(**local))
        assincrono = await emitir(cliente, tenant, lote(*itens, ambiente="simulacao"), LOTES)
        assert [d["campo"] for d in assincrono.json()["detalhes"]] == ["sincrono"]
        feito = await emitir(
            cliente, tenant, lote(*itens, ambiente="simulacao", sincrono=True), LOTES
        )
        assert feito.json()["estado"] == "processado", feito.text
        assert len({d["numero"] for d in feito.json()["documentos"]}) == 2
        assert transporte.envios == []
    finally:
        await remover_municipio(sessao_db, FORTALEZA)


async def test_onb_070_simulador_responde_que_o_rps_nao_existe() -> None:
    from app.nfse.abrasf204.driver import ConfiguracaoAbrasf204, DriverAbrasf204
    from app.nfse.abrasf204.simulador import MunicipioSimulado

    from tests.apoio_abrasf204 import URL_FICTICIA, prestador, rps_exemplo

    driver = DriverAbrasf204(
        configuracao=ConfiguracaoAbrasf204(codigo_ibge=FORTALEZA, url=URL_FICTICIA),
        transporte=MunicipioSimulado(),
    )
    consulta = await driver.consultar_nfse_por_rps(rps_exemplo().identificacao, prestador())
    assert (consulta.sucesso, consulta.codigo) == (False, "E4")


async def test_onb_003_serie_do_rps(cliente, prestador, transporte, sessao_db) -> None:
    transporte.respostas["GerarNfse"] = [
        gerar_ok(rps=1),
        gerar_recusado("E160"),
        ErroTransporteAbrasf("queda"),
    ]
    for _ in range(3):
        await emitir(cliente, prestador, corpo())

    async def serie(**filtros: Any):
        return await cliente.get(
            f"/v2/nfse-municipal/series/{SERIE}", params=filtros, headers=_cabecalho(prestador)
        )

    lida = await serie()
    assert lida.status_code == 200, lida.text
    assert lida.json() == {
        "modelo": "nfse-municipal",
        "serie": SERIE,
        "municipio": IBGE_FICTICIO,
        "ambiente": "homologacao",
        "proximo_numero": 4,
        "ultimo_autorizado": 1,
        "em_aberto": [3],
        "lacunas": [{"inicio": 2, "fim": 2}],
    }
    sem = await serie(ambiente="producao")
    assert sem.status_code == 422 and "config-fiscal" in sem.json()["detail"]
    config = await linha(TenantFiscalConfig)
    sessao_db.add(
        TenantFiscalConfig(
            tenant_id=config.tenant_id,
            ambiente=config.ambiente,
            municipio_ibge="5208707",
            serie_dps=SERIE,
        )
    )
    await sessao_db.commit()
    duas = await serie()
    assert duas.status_code == 422 and len(duas.json()["detalhes"]) == 2
    uma = await serie(municipio="5208707")
    assert (uma.json()["proximo_numero"], uma.json()["ultimo_autorizado"]) == (1, None)


async def test_fatura_da_v1_segue_saindo_da_configuracao(
    cliente, prestador, transporte, sessao_db
) -> None:
    """Formato anterior: o `payload` sem `conteudo_v2` usa a configuração fiscal, como antes."""
    await gravar(
        "UPDATE tenant_fiscal_configs SET extra = "
        """'{"incentivo_fiscal": false, "item_lista_servico": "17.01", "exigibilidade_iss": 1, "municipio_incidencia": "5208707", "iss_retido": false}'"""
    )
    da_v1 = await cliente.post(
        "/v1/emissoes",
        json={"valor": "10.00", "descricao": "Consultoria"},
        headers=_cabecalho(prestador, "chave-da-v1-0001"),
    )
    assert da_v1.status_code == 201, da_v1.text
    assert rps_enviado(transporte).findtext(f".//{N}ItemListaServico") == "17.01"
    fatura = await linha(Invoice)
    assert "conteudo_v2" not in fatura.payload
    assert await contar(DocumentoV2) == 0 and await contar(FiscalDocument) == 1


def test_competencia_e_data_do_dia_sem_dhemi() -> None:
    pedido = nfse_municipal.PedidoNfseMunicipalV2In.model_validate(corpo())
    assert nfse_municipal.data_de_emissao(pedido) == hoje_em_brasilia()
    assert isinstance(nfse_municipal.emissao(pedido).data_competencia, date)
    assert uuid.UUID(pedido.calculo.id)


async def test_trilha_do_evento_liga_o_pedido(cliente, prestador, transporte) -> None:
    ref = (await autorizada(cliente, prestador))["referencia"]
    await pedir(cliente, prestador, ref)
    evento = await linha(EventoV2)
    assert evento.estado == "registrado"
    assert await contar(InvoiceEvent) >= 4


# ---------------------------------------------------------------------------- apuração


async def _apurar(cliente, tenant) -> dict[str, Any]:
    resposta = await cliente.post(
        "/v1/apuracoes",
        json={"competencia": hoje_em_brasilia().isoformat()[:7]},
        headers=_cabecalho(tenant),
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def test_apuracao_usa_o_iss_que_o_municipio_apurou(
    cliente, prestador, transporte, sessao_db
) -> None:
    """A NFS-e municipal do v2 tem o ISS da nota (`ValorIss`), nunca a alíquota do cadastro (2 %)."""
    await sessao_db.execute(update(TenantFiscalConfig).values(aliquota_iss=0.02))
    await sessao_db.commit()
    await autorizada(cliente, prestador)
    apurada = await _apurar(cliente, prestador)
    assert (apurada["status"], apurada["total_iss"]) != ("pending", None), apurada
    assert apurada["total_iss"] == "75.00", apurada

    # Sem o valor na nota guardada e com o ISS exigível: indeterminado, pendente.
    documento = await linha(FiscalDocument)
    sem_valor = documento.xml_autorizado.replace("<ValorIss>75.00</ValorIss>", "")
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.id == documento.id)
        .values(xml_autorizado=sem_valor)
    )
    await sessao_db.commit()
    pendente = await _apurar(cliente, prestador)
    assert (pendente["status"], pendente["total_iss"]) == ("pending", None), pendente
    assert [p["codigo"] for p in pendente["pendencias"]] == ["ISS_NAO_APURADO"]

    # Isenção na própria nota: o ISS é calculado com alíquota zero (manual ABRASF 2.04, p. 9).
    isenta = sem_valor.replace(
        "<ExigibilidadeISS>1</ExigibilidadeISS>", "<ExigibilidadeISS>3</ExigibilidadeISS>"
    )
    assert isenta != sem_valor
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.id == documento.id)
        .values(xml_autorizado=isenta)
    )
    await sessao_db.commit()
    zerada = await _apurar(cliente, prestador)
    assert zerada["total_iss"] == "0.00" and not zerada["pendencias"], zerada


async def test_desconto_incondicionado_vai_para_a_fatura_nas_tres_rotas(
    cliente, prestador, transporte, sessao_db
) -> None:
    """A base do IBS/CBS na apuração tira o desconto incondicionado; o condicionado não sai dela."""
    desconto = {f"{VALORES}__vDescCondIncond": {"vDescIncond_cents": 1000, "vDescCond_cents": 250}}
    unitaria = await autorizada(cliente, prestador, **desconto)
    transporte.respostas["SubstituirNfse"] = [substituicao_ok()]
    nova = await emitir(
        cliente, prestador, substituta(**desconto), f"{BASE}/{unitaria['referencia']}/substituicao"
    )
    assert nova.status_code == 201, nova.text
    transporte.respostas["RecepcionarLoteRps"] = [recepcao_ok()]
    pedido = lote(corpo(**desconto))
    assert (await emitir(cliente, prestador, pedido, LOTES)).status_code == 201
    faturas = (await sessao_db.scalars(select(Invoice).order_by(Invoice.created_at))).all()
    assert len(faturas) == 3
    assert [str(f.valor_desconto) for f in faturas] == ["10.00"] * 3


# ---------------------------------------------------------------------------- duas filiais no município (ONB-071)

FILIAL = "11222333000262"


async def _filial(cliente, tenant, municipio: str = IBGE_FICTICIO, **campos: Any) -> None:
    """A segunda configuração do município: a filial, com série própria. A da matriz passa a dizer o CNPJ dela (sem
    isso, o `PUT` da filial completaria a da matriz em vez de criar outra)."""
    await gravar(
        f"UPDATE tenant_fiscal_configs SET cnpj_prestador = '{CNPJ_PRESTADOR}' WHERE cnpj_prestador IS NULL"
    )
    resposta = await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": municipio,
            "uf": "GO",
            "ambiente": "homologacao",
            "aderente_emissor_nacional": False,
            "regime_tributario": 3,
            "simples_nacional": False,
            "serie_dps": "B1",
            "inscricao_municipal": "54321",
            "cnpj_prestador": FILIAL,
            **campos,
        },
        headers=_cabecalho(tenant),
    )
    assert resposta.status_code == 200, resposta.text
    await gravar(
        "UPDATE tenant_fiscal_configs SET aderente_confirmado_em = now(), "
        """extra = '{"incentivo_fiscal": false}' WHERE aderente_confirmado_em IS NULL"""
    )


def _ultimo(transporte, operacao: Operacao):
    """Os dados do último envio da operação (outras operações, como consultas, podem vir depois)."""
    envio = [e for e in transporte.envios if e["operacao"] == operacao.value][-1]
    return dados_do_envio(envio["corpo"], operacao)


async def test_onb_071_matriz_segue_emitindo_depois_da_filial_nas_tres_rotas(
    cliente, prestador, transporte, sessao_db
) -> None:
    """A filial cadastrada no mesmo município não para a matriz: a configuração é a do `emitente.CNPJ`."""
    antiga = await autorizada(cliente, prestador)
    await _filial(cliente, prestador)
    assert await contar(TenantFiscalConfig) == 2

    transporte.respostas["GerarNfse"] = [gerar_ok("2026000002", rps=2)]
    unitaria = await emitir(cliente, prestador, corpo())
    assert unitaria.status_code == 201, unitaria.text
    assert _ultimo(transporte, Operacao.GERAR_NFSE).findtext(f".//{N}Serie") == SERIE

    transporte.respostas["SubstituirNfse"] = [
        envelope_soap(
            Operacao.SUBSTITUIR_NFSE,
            retorno_substituicao(substituidora="2026000003", rps_substituta=3),
        )
    ]
    nova = await emitir(
        cliente, prestador, substituta(), f"{BASE}/{antiga['referencia']}/substituicao"
    )
    assert nova.status_code == 201, nova.text
    assert _ultimo(transporte, Operacao.SUBSTITUIR_NFSE).findtext(f".//{N}Serie") == SERIE

    transporte.respostas["RecepcionarLoteRps"] = [recepcao_ok()]
    enviado = await emitir(cliente, prestador, lote(), LOTES)
    assert enviado.status_code == 201, enviado.text
    series = {n.text for n in _ultimo(transporte, Operacao.RECEPCIONAR_LOTE_RPS).iter(f"{N}Serie")}
    assert series == {SERIE}


async def test_onb_071_preflight_municipal_confere_a_configuracao_de_cada_filial(
    cliente, sessao_db, transporte
) -> None:
    """Duas filiais no município: o preflight de cada CNPJ lê a configuração dela, não a primeira que achar."""
    tenant = await _tenant(cliente, sessao_db, FORTALEZA)
    await registrar_municipio(sessao_db, FORTALEZA)
    await _filial(cliente, tenant, FORTALEZA, uf="CE")
    # Só a filial fica sem `incentivo_fiscal`: o preflight dela acusa, o da matriz não.
    await gravar(
        f"UPDATE tenant_fiscal_configs SET extra = '{{}}' WHERE cnpj_prestador = '{FILIAL}'"
    )

    async def item(cnpj: str) -> dict[str, Any]:
        resposta = await cliente.get(
            "/v2/preflight",
            params={
                "modelo": "nfse-municipal",
                "ambiente": "homologacao",
                "cnpj": cnpj,
                "municipio": FORTALEZA,
            },
            headers=_cabecalho(tenant),
        )
        assert resposta.status_code == 200, resposta.text
        return next(i for i in resposta.json()["itens"] if i["item"] == "cadastro_municipal")

    matriz, filial = await item(CNPJ_PRESTADOR), await item(FILIAL)
    assert (matriz["situacao"], matriz["codigo"]) == ("ok", None), matriz
    assert (filial["situacao"], filial["codigo"]) == ("falta", "PEDIDO_INVALIDO"), filial
    assert "`incentivo_fiscal`" in filial["detalhe"]


async def test_onb_003_071_serie_com_duas_filiais_no_municipio(
    cliente, prestador, transporte, sessao_db
) -> None:
    """Matriz e filial na mesma série do município: `cnpj` escolhe a sequência; sem ele, a recusa diz o que falta."""
    await autorizada(cliente, prestador)
    await _filial(cliente, prestador, serie_dps=SERIE, proximo_numero_dps=50)

    async def serie(**filtros: Any):
        return await cliente.get(
            f"/v2/nfse-municipal/series/{SERIE}",
            params={"municipio": IBGE_FICTICIO, **filtros},
            headers=_cabecalho(prestador),
        )

    sem_cnpj = await serie()
    assert sem_cnpj.status_code == 422, sem_cnpj.text
    assert "`cnpj`" in sem_cnpj.json()["detail"]
    assert {d["esperado"] for d in sem_cnpj.json()["detalhes"]} == {CNPJ_PRESTADOR, FILIAL}
    matriz = (await serie(cnpj=CNPJ_PRESTADOR)).json()
    assert (matriz["proximo_numero"], matriz["ultimo_autorizado"]) == (2, 1), matriz
    filial = (await serie(cnpj=FILIAL)).json()
    # O RPS 1 é da matriz: na sequência da filial ele não aparece, nem como autorizado nem como lacuna.
    assert (filial["proximo_numero"], filial["ultimo_autorizado"]) == (50, None), filial
    assert filial["lacunas"] == [{"inicio": 1, "fim": 49}]


async def test_onb_040_reconsulta_do_documento_decide_o_cancelamento_pendente_pela_nota(
    cliente, prestador, transporte
) -> None:
    """`cancelamento_pendente`: a reconsulta do documento pergunta ao município pela nota (o transporte municipal)."""
    ref = (await autorizada(cliente, prestador))["referencia"]
    transporte.respostas["CancelarNfse"] = [ErroTransporteAbrasf("queda")]
    assert (await pedir(cliente, prestador, ref)).status_code == 504
    assert (await ler(cliente, prestador, ref)).json()["estado"] == "cancelamento_pendente"
    transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(cancelada=True)]
    antes = transporte.operacoes().count("ConsultarNfsePorRps")
    reconsultado = await ler(cliente, prestador, f"{ref}/reconsultar", "post")
    assert reconsultado.status_code == 200, reconsultado.text
    assert reconsultado.json()["estado"] == "cancelado", reconsultado.text
    assert transporte.operacoes().count("ConsultarNfsePorRps") == antes + 1


@pytest.mark.parametrize(
    "caminho", [f"{VALORES}__vServPrest__vServ_cents", f"{VALORES}__trib__tribMun__pAliq_ppm"]
)
async def test_onb_011_centavos_e_ppm_em_texto_sao_422_sem_envio(
    cliente, prestador, transporte, caminho
) -> None:
    resposta = await emitir(cliente, prestador, corpo(**{caminho: "20000"}))
    assert resposta.status_code == 422, resposta.text
    (erro,) = resposta.json()["detail"]
    assert (erro["type"], erro["loc"]) == ("int_type", ["body", *caminho.split("__")])
    assert transporte.envios == [] and await contar(DocumentoV2) == 0
