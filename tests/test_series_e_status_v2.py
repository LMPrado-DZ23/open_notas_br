"""`series/{serie}` e `status-servico` em todo modelo do contrato v2 (ONB-003), pela rota e com PostgreSQL real."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.api.v1 import nfe_emissao
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.contrato_v2.status_servico import CONSULTAS
from app.core.resiliencia import registro_padrao
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.webservice_sefaz import WebserviceSefaz
from lxml import etree

from notasbr.chave import montar_chave
from tests.contrato_v2_transportes_comum import autorizado
from tests.nfe_comum import tenant_com_escopo
from tests.test_contrato_v2_nfse import Sefin

MATRIZ, FILIAL = "11222333000181", "11222333000262"
COM_STATUS = sorted(str(m) for m in CONSULTAS)
NO_ROUTER_PROPRIO = ["nfag", "nfcom", "nfgas"]


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _ler(cliente, tenant, rota: str, **params: Any):
    return await cliente.get(f"/v2/{rota}", params=params, headers=tenant["cabecalho"])


# ---------------------------------------------------------------------------- status do serviço


def test_onb_003_todo_modelo_com_autorizador_tem_status() -> None:
    com_autorizador = {str(m.slug) for m in MODELOS.values() if m.motor_v2 and m.codigo}
    assert com_autorizador == {*COM_STATUS, *NO_ROUTER_PROPRIO}


@pytest.mark.parametrize("modelo", [*COM_STATUS, *NO_ROUTER_PROPRIO])
async def test_onb_003_status_em_simulacao(cliente, tenant_pronto, modelo) -> None:
    lido = await _ler(
        cliente, tenant_pronto, f"{modelo}/status-servico", uf="RS", ambiente="simulacao"
    )
    assert lido.status_code == 200, lido.text
    assert (lido.json()["modelo"], lido.json()["cStat"]) == (modelo, "107")


@pytest.mark.parametrize("modelo", COM_STATUS)
async def test_onb_003_status_em_homologacao_fala_com_o_autorizador_do_modelo(
    cliente, app_teste, tenant_pronto, sessao_db, modelo
) -> None:
    consulta = CONSULTAS[ModeloV2(modelo)]
    raiz = etree.QName(consulta.servico.retorno_fiscal)
    envios: list[tuple[str, bytes]] = []

    class Autorizador:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            envios.append((url, corpo))
            return (
                '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
                f'<{raiz.localname} xmlns="{raiz.namespace}"><tpAmb>2</tpAmb><cStat>108</cStat>'
                f"<xMotivo>Servico Paralisado</xMotivo></{raiz.localname}></soap:Body></soap:Envelope>"
            ).encode()

    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Autorizador()
    if consulta.no_catalogo is not None:
        servico, codigo = consulta.no_catalogo
        sem = await _ler(cliente, tenant_pronto, f"{modelo}/status-servico", uf="RS")
        assert sem.status_code == 501 and sem.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        sessao_db.add(
            WebserviceSefaz(
                uf="RS",
                modelo=codigo,
                ambiente="2",
                servico=servico,
                url=f"https://{modelo}.invalid/ws",
                fonte_url="https://fonte.invalid",
            )
        )
        await sessao_db.commit()
    lido = await _ler(cliente, tenant_pronto, f"{modelo}/status-servico", uf="rs")
    assert lido.status_code == 200, lido.text
    assert (lido.json()["cStat"], lido.json()["autoridade"], lido.json()["uf"]) == (
        "108",
        "sefaz",
        "RS",
    )
    [(url, corpo)] = envios
    assert url.startswith("https://")
    pedido = etree.fromstring(corpo).find(f".//{{{raiz.namespace}}}xServ").getparent()
    assert etree.QName(pedido).localname == raiz.localname[3:].replace("Cons", "cons", 1)
    assert pedido.findtext(f"{{{raiz.namespace}}}tpAmb") == "2"


@pytest.mark.parametrize("modelo", ["nfse-nacional", "nfse-municipal"])
async def test_onb_003_nfse_nao_tem_servico_de_status(cliente, tenant_pronto, modelo) -> None:
    lido = await _ler(cliente, tenant_pronto, f"{modelo}/status-servico", uf="GO")
    assert lido.status_code == 409 and lido.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
    assert "ABRASF" in lido.json()["detail"]


async def test_onb_003_capacidades_anunciam_o_status_que_a_rota_atende(
    cliente, tenant_pronto
) -> None:
    """`servicos.status_servico` em `/v2/capacidades` é exatamente o que `GET /v2/{modelo}/status-servico` responde, em
    todo modelo: anunciado responde em simulação; não anunciado é 409 `CAPACIDADE_INDISPONIVEL` (ou modelo sem motor)."""
    capacidades = await _ler(cliente, tenant_pronto, "capacidades")
    assert capacidades.status_code == 200, capacidades.text
    for modelo in capacidades.json()["modelos"]:
        anunciado = modelo["servicos"]["status_servico"]
        lido = await _ler(
            cliente,
            tenant_pronto,
            f"{modelo['modelo']}/status-servico",
            uf="RS",
            ambiente="simulacao",
        )
        if anunciado:
            assert lido.status_code == 200, (modelo["modelo"], lido.text)
        else:
            assert lido.status_code in (409, 501), (modelo["modelo"], lido.text)
            assert lido.json()["codigo"] in ("CAPACIDADE_INDISPONIVEL", "MODELO_SEM_MOTOR"), modelo[
                "modelo"
            ]
    nfse = [m for m in capacidades.json()["modelos"] if m["modelo"].startswith("nfse")]
    assert nfse and not any(m["servicos"]["status_servico"] for m in nfse)


# ---------------------------------------------------------------------------------------- série


def _documento(tenant: dict[str, Any], codigo: str, numero: int, cnpj: str, **campos: Any):
    return FiscalDocument(
        tenant_id=uuid.UUID(tenant["tenant"]["id"]),
        tipo_documento=TipoDocumento.DCE,
        **{
            "ambiente": AmbienteFiscal.HOMOLOGACAO,
            "numero": str(numero),
            "serie": "3",
            "chave": montar_chave(
                c_uf="43",
                aamm="2612",
                cnpj=cnpj,
                modelo=codigo,
                serie=3,
                numero=numero,
                c_nf="12345678",
            ),
            **campos,
        },
    )


@pytest.mark.parametrize(
    "modelo", ["bpe", "bpe-tm", "bpe-ta", "dce", "nf3e", "nfag", "nfcom", "nfgas"]
)
async def test_onb_003_serie_por_emitente_e_ambiente(
    cliente, tenant_pronto, sessao_db, modelo
) -> None:
    codigo = str(MODELOS[ModeloV2(modelo)].codigo)
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    vazia = (await _ler(cliente, tenant_pronto, f"{modelo}/series/3")).json()
    assert (vazia["proximo_numero"], vazia["emitente"], vazia["lacunas"]) == (1, None, [])

    def contador(cnpj: str, ambiente: str, proximo: int) -> NumeracaoIdentidade:
        return NumeracaoIdentidade(
            tenant_id=tenant_id,
            cnpj_emitente=cnpj,
            modelo=int(codigo),
            serie=3,
            ambiente=ambiente,
            proximo_numero=proximo,
        )

    sessao_db.add_all(
        [
            contador(MATRIZ, "2", 6),
            _documento(tenant_pronto, codigo, 1, MATRIZ, protocolo="1", codigo_status="100"),
            _documento(tenant_pronto, codigo, 2, MATRIZ, codigo_status="999"),
            _documento(tenant_pronto, codigo, 3, MATRIZ, codigo_status="SEM_CONF"),
            _documento(tenant_pronto, codigo, 4, MATRIZ, protocolo="4", codigo_status="100"),
            # Fora da sequência: outra filial, outro modelo com o mesmo número e outro ambiente.
            _documento(tenant_pronto, codigo, 5, FILIAL, protocolo="5", codigo_status="100"),
            _documento(tenant_pronto, "57", 5, MATRIZ, protocolo="5", codigo_status="100"),
        ]
    )
    await sessao_db.commit()
    lida = (await _ler(cliente, tenant_pronto, f"{modelo}/series/3")).json()
    assert lida == {
        "modelo": modelo,
        "serie": 3,
        "emitente": MATRIZ,
        "tp_amb": "2",
        "proximo_numero": 6,
        "ultimo_autorizado": 4,
        "denegados": [],
        "em_aberto": [3],
        "inutilizadas": [],
        "em_inutilizacao": [],
        "lacunas": [{"inicio": 2, "fim": 2}, {"inicio": 5, "fim": 5}],
        # Só NF-e e NFC-e têm inutilização.
        "inutilizacao_disponivel": None,
    }
    sessao_db.add_all([contador(FILIAL, "2", 9), contador(MATRIZ, "1", 40)])
    await sessao_db.commit()
    varias = await _ler(cliente, tenant_pronto, f"{modelo}/series/3")
    assert varias.status_code == 422 and len(varias.json()["detalhes"]) == 3
    filial = await _ler(cliente, tenant_pronto, f"{modelo}/series/3", cnpj=FILIAL)
    assert (filial.json()["proximo_numero"], filial.json()["ultimo_autorizado"]) == (9, 5)
    producao = await _ler(
        cliente, tenant_pronto, f"{modelo}/series/3", cnpj=MATRIZ, ambiente="producao"
    )
    assert (producao.json()["proximo_numero"], producao.json()["ultimo_autorizado"]) == (40, None)

    vizinho = await tenant_com_escopo(cliente)
    de_fora = (await _ler(cliente, vizinho, f"{modelo}/series/3")).json()
    assert (de_fora["proximo_numero"], de_fora["ultimo_autorizado"]) == (1, None)


@pytest.mark.parametrize("modelo", ["cte", "cteos", "cte-simplificado", "mdfe"])
async def test_onb_003_serie_do_transporte(cliente, tenant_pronto, sessao_db, modelo) -> None:
    feito = await autorizado(cliente, tenant_pronto, modelo, ambiente="simulacao")
    serie = feito["serie"]
    lida = (await _ler(cliente, tenant_pronto, f"{modelo}/series/{serie}")).json()
    emitente = feito["chave"][6:20]
    assert (lida["emitente"], lida["tp_amb"]) == (emitente, "2")
    assert lida["ultimo_autorizado"] == feito["numero"]
    assert lida["proximo_numero"] == feito["numero"] + 1
    # A numeração do transporte é do emitente e do ambiente (`numeracao_identidades`), como a da NF-e.
    contador = (await sessao_db.scalars(_identidades(tenant_pronto))).one()
    contador.proximo_numero += 1
    await sessao_db.commit()
    depois = (await _ler(cliente, tenant_pronto, f"{modelo}/series/{serie}")).json()
    assert depois["lacunas"] == [{"inicio": feito["numero"] + 1, "fim": feito["numero"] + 1}]
    mesma = (await _ler(cliente, tenant_pronto, f"{modelo}/series/{serie}", cnpj=emitente)).json()
    assert mesma == depois
    # Outro ambiente é outra sequência: nada da homologação aparece nela.
    producao = await _ler(cliente, tenant_pronto, f"{modelo}/series/{serie}", ambiente="producao")
    assert producao.status_code == 200, producao.text
    assert (producao.json()["proximo_numero"], producao.json()["ultimo_autorizado"]) == (1, None)


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_onb_003_serie_da_nfe_recorta_por_emitente_e_ambiente(
    cliente, tenant_pronto, modelo
) -> None:
    """NF-e e NFC-e: o contador é do emitente e do ambiente; `cnpj` e `ambiente` escolhem a sequência."""
    assert (await _ler(cliente, tenant_pronto, f"{modelo}/series/1")).status_code == 200
    for filtro in ({"cnpj": "11222333000181"}, {"ambiente": "producao"}):
        recorte = await _ler(cliente, tenant_pronto, f"{modelo}/series/1", **filtro)
        assert recorte.status_code == 200, recorte.text
        assert (recorte.json()["proximo_numero"], recorte.json()["lacunas"]) == (1, [])


def _identidades(tenant: dict[str, Any]):
    from sqlalchemy import select

    return select(NumeracaoIdentidade).where(
        NumeracaoIdentidade.tenant_id == uuid.UUID(tenant["tenant"]["id"])
    )


async def test_onb_003_serie_da_dps_nacional(cliente, sessao_db, monkeypatch) -> None:
    """A mesma leitura serve à DPS: o município está no `Id` dela."""
    from app.nfse.adapter import SefinMockAdapter

    from tests.test_contrato_v2_nfse import BASE, pedido
    from tests.test_fase2_certificado import SENHA, gerar_pfx
    from tests.test_integracoes import cabecalho

    dados = await tenant_com_escopo(cliente)
    tenant = {**dados["tenant"], "api_key": dados["cabecalho"]["X-API-Key"]}
    await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": "5208707",
            "ambiente": "homologacao",
            "simples_nacional": False,
            "regime_tributario": 3,
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "7",
        },
        headers=cabecalho(tenant),
    )
    await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("a1.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho(tenant),
    )
    falsa = Sefin()
    for metodo in ("emitir", "consultar_dps", "consultar_nfse"):
        monkeypatch.setattr(
            SefinMockAdapter, metodo, lambda _s, *a, _m=metodo, **k: getattr(falsa, _m)(*a, **k)
        )
    corpo = pedido()
    feito = await cliente.post(
        BASE,
        json=corpo,
        headers={**cabecalho(tenant), "Idempotency-Key": corpo["referencia"]},
    )
    assert feito.status_code == 201, feito.text
    lida = await _ler(cliente, dados, "nfse-nacional/series/7")
    assert lida.status_code == 200, lida.text
    assert (lida.json()["ultimo_autorizado"], lida.json()["proximo_numero"]) == (1, 2)
    assert (lida.json()["municipio"], lida.json()["lacunas"]) == ("5208707", [])
