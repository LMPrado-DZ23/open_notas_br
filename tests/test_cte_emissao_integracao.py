"""CT-e pela rota de emissão (`POST /v1/transportes/cte/emitir`), de ponta a ponta, para cada tipo e cada modal.

PostgreSQL real, certificado sintético do tenant e transporte simulado que autoriza **a chave que recebeu** (o
protocolo devolvido é o da chave enviada, nunca um valor fixo de outra). Para cada `tpCTe` (0, 1 e 3) e cada modal
(01 a 06) o teste confere, em ordem:

1. a resposta é autorizada e traz o protocolo da chave;
2. o XML que saiu para o autorizador valida no XSD do CT-e **e** no do modal (`app.cte.validar`), com os grupos
   próprios do tipo ou do modal e os valores do pedido, e leva o `infRespTec` do tenant (sem `idCSRT` nem `hashCSRT`);
3. o `cteProc` gravado valida no `procCTe_v4.00.xsd` e traz o mesmo CT-e que saiu;
4. a consulta por chave devolve o documento autorizado, com o mesmo protocolo;
5. o DACTE do documento gravado (extração e PDF) sai com o que o tipo ou o modal exige (Anexo II do MOC: tipo do
   CT-e na identificação; no modal não rodoviário, o quadro do modal).

Complementar e substituição partem do CT-e original autorizado antes, pela mesma rota. Cada tipo e cada modal tem
ainda uma recusa local, com a rejeição citada, que dá 422 sem gravar documento e sem chamar a rede.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.cte import NS as NS_CTE
from app.cte import validar
from app.cte.autorizacao import validar_proc
from app.danfe.cte import extrair_dacte
from app.db.models.invoice import FiscalDocument
from lxml import etree
from sqlalchemy import func, select

from tests import cteos_comum
from tests.cte_comum import CNPJ, chave_cte, chave_nfe, pedido
from tests.golden_pdf import colapsar, texto_normalizado
from tests.test_contingencia_cte import (
    URL_CONSULTA_NORMAL,
    URL_NORMAL,
    _circuitos_limpos,  # noqa: F401
    _cte_enviado,
    endpoints,  # noqa: F401
    ret_cte,
    roteador,  # noqa: F401
)
from tests.test_cte_conteudo import _complementar
from tests.test_cte_modais import (
    AQUAVIARIO,
    FERROVIARIO,
    MODAIS,
    do_modal,
)
from tests.test_responsavel_tecnico import _configurar
from tests.test_responsavel_tecnico_transportes import ESPERADO, _grupo

EMITIR = "/v1/transportes/cte/emitir"
ORIGINAL = chave_cte(numero=5)
IDENTIDADE = {"numero": 6, "chave": chave_cte(numero=6)}
#: `nProt` que `ret_cte` devolve (o transporte simulado só troca a chave).
PROTOCOLO = "152260000000321"
NS = f"{{{NS_CTE}}}"


def _carga_sem_valor() -> dict[str, Any]:
    return {**pedido()["carga"], "valor": None}


# Cada caso: corpo do pedido, o que o XML enviado tem de trazer e o que o DACTE mostra.
CASOS: dict[str, dict[str, Any]] = {
    "tpCTe-0": {
        "corpo": lambda: pedido(**IDENTIDADE),
        "tipo": "0",
        "modal": "01",
        "dacte_tipo": "0-Normal",
    },
    "tpCTe-1": {
        "corpo": lambda: pedido(**IDENTIDADE, **_complementar(chaves_complementadas=[ORIGINAL])),
        "tipo": "1",
        "modal": "01",
        "dacte_tipo": "1-Complemento de Valores",
        "original": True,
    },
    "tpCTe-3": {
        "corpo": lambda: pedido(
            **IDENTIDADE, tipo_cte="3", substituicao={"chave": ORIGINAL, "altera_tomador": True}
        ),
        "tipo": "3",
        "modal": "01",
        "dacte_tipo": "3-Substituto",
        "original": True,
    },
    "modal-01": {
        "corpo": lambda: pedido(**IDENTIDADE),
        "tipo": "0",
        "modal": "01",
        "dacte_tipo": "0-Normal",
        "dacte_modal": ("01-Rodoviário", ""),
        "valores": {"12345678"},
    },
    "modal-02": {
        "corpo": lambda: do_modal("02", **IDENTIDADE),
        "tipo": "0",
        "modal": "02",
        "dacte_tipo": "0-Normal",
        "dacte_modal": ("02-Aéreo", "INFORMAÇÕES ESPECÍFICAS DO MODAL AÉREO"),
        "valores": {"123456789", "12345678901", "2026-12-01", "100X100X100", "G", "123", "12.50"},
        "detalhes": {"NÚMERO DA MINUTA": "123456789", "DATA PREVISTA DA ENTREGA": "01/12/2026"},
    },
    "modal-03": {
        "corpo": lambda: do_modal("03", **IDENTIDADE),
        "tipo": "0",
        "modal": "03",
        "dacte_tipo": "0-Normal",
        "dacte_modal": ("03-Aquaviário", "INFORMAÇÕES ESPECÍFICAS DO MODAL AQUAVIÁRIO"),
        "valores": {"100.00", "10.00", "NAVIO TESTE", "BALSA 1", "BALSA 2", "ABC123"},
        "detalhes": {"NAVIO": "NAVIO TESTE", "BALSAS": "BALSA 1, BALSA 2", "AFRMM": "10,00"},
    },
    "modal-04": {
        "corpo": lambda: do_modal("04", **IDENTIDADE),
        "tipo": "0",
        "modal": "04",
        "dacte_tipo": "0-Normal",
        "dacte_modal": ("04-Ferroviário", "INFORMAÇÕES ESPECÍFICAS DO MODAL FERROVIÁRIO"),
        "valores": {"50.00", "11444777000161", "FB", "FERROVIA B", "RUA F", "GOIANIA"},
        "detalhes": {"TIPO DE TRÁFEGO": "1-Mútuo", "FLUXO FERROVIÁRIO": "FLX1"},
    },
    "modal-05": {
        "corpo": lambda: do_modal("05", **IDENTIDADE),
        "tipo": "0",
        "modal": "05",
        "dacte_tipo": "0-Normal",
        "dacte_modal": ("05-Dutoviário", "INFORMAÇÕES ESPECÍFICAS DO MODAL DUTOVIÁRIO"),
        "valores": {"1.500000", "2026-11-01", "2026-11-30", "PE01", "PS01", "CT-2026"},
        "detalhes": {"PONTO DE ENTRADA": "PE01", "CONTRATO": "CT-2026"},
    },
    "modal-06": {
        "corpo": lambda: do_modal("06", **IDENTIDADE),
        "tipo": "0",
        "modal": "06",
        "dacte_tipo": "0-Normal",
        "dacte_modal": ("06-Multimodal", "INFORMAÇÕES ESPECÍFICAS DO MODAL MULTIMODAL"),
        "valores": {"COTM123", "SEGURADORA TESTE", "AP1", "AV1"},
        "detalhes": {
            "CERTIFICADO DO OPERADOR DE TRANSPORTE MULTIMODAL (COTM)": "COTM123",
            "SEGURADORA": "SEGURADORA TESTE",
        },
    },
}

# Uma recusa local por tipo e por modal: (corpo, trecho esperado). Modal 01 e 05 não têm rejeição própria no
# Anexo I do repositório: a regra deles é a do grupo do modal (RNTRC no rodoviário; grupo `dutoviario`), sem código.
RECUSAS: dict[str, tuple[Any, str]] = {
    "tpCTe-0": (lambda: pedido(**IDENTIDADE, cfop="6101"), "rejeição 676"),
    "tpCTe-1": (
        lambda: pedido(**IDENTIDADE, **_complementar(chaves_complementadas=[])),
        "rejeição 459",
    ),
    "tpCTe-3": (lambda: pedido(**IDENTIDADE, tipo_cte="3"), "rejeição 505"),
    "modal-01": (lambda: pedido(**IDENTIDADE, rntrc=None), "RNTRC"),
    "modal-02": (
        lambda: do_modal("02", **IDENTIDADE, carga=_carga_sem_valor()),
        "rejeição 581",
    ),
    "modal-03": (
        lambda: pedido(
            **IDENTIDADE,
            modal="03",
            rntrc=None,
            aquaviario={**AQUAVIARIO, "containers": [{"numero": "ABCU1234567"}]},
        ),
        "rejeição 526",
    ),
    "modal-04": (
        lambda: pedido(
            **IDENTIDADE,
            modal="04",
            rntrc=None,
            ferroviario={k: v for k, v in FERROVIARIO.items() if k != "trafego_mutuo"},
        ),
        "rejeição 582",
    ),
    "modal-05": (
        lambda: pedido(**IDENTIDADE, modal="05", rntrc=None),
        "exige o grupo duto",
    ),
    "modal-06": (
        lambda: do_modal("06", **IDENTIDADE, carga=_carga_sem_valor()),
        "rejeição 581",
    ),
}


@pytest.fixture
def autorizador(request):
    """O autorizador simulado: autoriza a chave do CT-e que chegou e guarda o XML enviado."""
    rota = request.getfixturevalue("roteador")
    enviados: list[bytes] = []

    async def responde(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        xml = _cte_enviado(corpo)
        enviados.append(xml)
        chave = etree.fromstring(xml).find(f"{NS}infCte").get("Id").removeprefix("CTe")
        return ret_cte(chave)

    rota.respostas[URL_NORMAL] = responde
    rota.xml_enviados = enviados
    return rota


async def _emitir(cliente, cabecalho: dict, corpo: dict):
    return await cliente.post(EMITIR, json=corpo, headers=cabecalho)


async def _gravado(sessao_db, chave: str) -> FiscalDocument:
    sessao_db.expire_all()
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None, f"CT-e {chave} não foi gravado"
    return documento


def _folhas(elemento: etree._Element) -> set[str]:
    return {e.text for e in elemento.iter() if len(e) == 0 and e.text and e.text.strip()}


def _t(inf: etree._Element, caminho: str) -> str | None:
    return inf.findtext("/".join(f"{NS}{parte}" for parte in caminho.split("/")))


def _confere_xml(nome: str, caso: dict[str, Any], xml: bytes, corpo: dict[str, Any]) -> None:
    validar(xml)  # XSD do CT-e e, pelo `modal` do pedido, o do modal (rejeição 580)
    raiz = etree.fromstring(xml)
    inf = raiz.find(f"{NS}infCte")
    assert inf.get("Id") == f"CTe{corpo['chave']}"
    assert _t(inf, "ide/tpCTe") == caso["tipo"]
    assert _t(inf, "ide/modal") == caso["modal"]
    assert _t(inf, "emit/CNPJ") == CNPJ
    assert _t(inf, "vPrest/vTPrest") == corpo["valor_total"]
    assert _t(inf, "vPrest/vRec") == corpo["valor_receber"]

    if caso["tipo"] == "0" or caso["tipo"] == "3":
        assert inf.find(f"{NS}infCTeNorm") is not None
        assert chave_nfe() in _folhas(inf.find(f"{NS}infCTeNorm/{NS}infDoc"))
        assert inf.find(f"{NS}infCteComp") is None
    if caso["tipo"] == "1":
        assert inf.find(f"{NS}infCTeNorm") is None
        assert [e.findtext(f"{NS}chCTe") for e in inf.iter(f"{NS}infCteComp")] == [ORIGINAL]
    if caso["tipo"] == "3":
        assert _t(inf, "infCTeNorm/infCteSub/chCte") == ORIGINAL
        assert _t(inf, "infCTeNorm/infCteSub/indAlteraToma") == "1"

    modal = caso["modal"]
    if modal == "01":
        if caso["tipo"] != "1":
            assert _t(inf, "infCTeNorm/infModal/rodo/RNTRC") == "12345678"
    else:
        tag = MODAIS[modal][0]
        grupo = inf.find(f"{NS}infCTeNorm/{NS}infModal/{NS}{tag}")
        assert grupo is not None, f"infModal/{tag} ausente"
        assert caso["valores"] <= _folhas(grupo)

    # `infRespTec` do tenant em todos os tipos e modais: contato, sem `idCSRT` nem `hashCSRT`.
    assert _grupo(xml, NS) == ESPERADO


async def _parte_do_original(cliente, cabecalho: dict, autorizador) -> None:
    resposta = await _emitir(cliente, cabecalho, pedido(numero=5, chave=ORIGINAL))
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["autorizado"] is True
    assert len(autorizador.xml_enviados) == 1


@pytest.mark.usefixtures("endpoints")
@pytest.mark.parametrize("nome", sorted(CASOS))
async def test_emissao_do_tipo_ou_modal_ponta_a_ponta(
    nome,
    cliente,
    tenant_pronto,
    autorizador,
    sessao_db,
) -> None:
    caso = CASOS[nome]
    cab = tenant_pronto["cabecalho"]
    await _configurar(cliente, cab)
    if caso.get("original"):
        await _parte_do_original(cliente, cab, autorizador)

    corpo = caso["corpo"]()
    resposta = await _emitir(cliente, cab, corpo)

    # 1. autorizada, com o protocolo da chave enviada
    assert resposta.status_code == 200, resposta.text
    saida = resposta.json()
    assert (saida["autorizado"], saida["cstat"], saida["chave"]) == (True, "100", corpo["chave"])
    assert saida["protocolo"] == PROTOCOLO
    assert autorizador.urls()[-1] == URL_NORMAL

    # 2. o XML que saiu
    enviado = autorizador.xml_enviados[-1]
    _confere_xml(nome, caso, enviado, corpo)

    # 3. o `cteProc` gravado
    documento = await _gravado(sessao_db, corpo["chave"])
    assert (documento.codigo_status, documento.protocolo) == ("100", PROTOCOLO)
    assert documento.xml_assinado.encode() == enviado
    proc = documento.xml_autorizado.encode()
    validar_proc(proc)
    raiz_proc = etree.fromstring(proc)
    assert raiz_proc.tag == f"{NS}cteProc"
    assert raiz_proc.find(f"{NS}protCTe/{NS}infProt/{NS}chCTe").text == corpo["chave"]
    assert raiz_proc.find(f"{NS}CTe/{NS}infCte").get("Id") == f"CTe{corpo['chave']}"
    assert _grupo(proc, NS) == ESPERADO

    # 4. a consulta devolve o documento autorizado
    autorizador.respostas[URL_CONSULTA_NORMAL] = cteos_comum.ret_cons_sit(
        chave=corpo["chave"], protocolo=PROTOCOLO
    )
    consulta = await cliente.get(
        "/v1/transportes/consulta",
        params={"documento": "cte", "chave": corpo["chave"], "uf": "GO", "ambiente": "2"},
        headers=cab,
    )
    assert consulta.status_code == 200, consulta.text
    assert (consulta.json()["autorizada"], consulta.json()["protocolo"]) == (True, PROTOCOLO)
    assert consulta.json()["chave"] == corpo["chave"]
    documento = await _gravado(sessao_db, corpo["chave"])
    assert documento.xml_autorizado.encode() == proc  # a reconciliação não troca a prova gravada

    # 5. o DACTE do documento gravado
    dados = extrair_dacte(proc)
    assert dados.chave == corpo["chave"]
    assert dados.protocolo.startswith(PROTOCOLO)
    assert dados.tipo_cte == caso["dacte_tipo"]
    modal_dacte, titulo = caso.get("dacte_modal", (None, None))
    if modal_dacte is not None:
        assert dados.modal == modal_dacte
        assert dados.modal_titulo == titulo
    if caso["modal"] == "01":
        assert dados.rntrc == ("12345678" if caso["tipo"] != "1" else "")
        assert dados.modal_detalhes == []
    else:
        detalhes = dict(dados.modal_detalhes)
        for rotulo, valor in caso["detalhes"].items():
            assert detalhes[rotulo] == valor
        assert dados.rntrc == ""

    pdf = await cliente.post(
        "/v1/representacoes",
        params={"formato": "dacte"},
        files={"arquivo": ("cte.xml", proc, "application/xml")},
        headers=cab,
    )
    assert pdf.status_code == 200, pdf.text
    assert pdf.content.startswith(b"%PDF")
    texto = colapsar(texto_normalizado(pdf.content))
    assert caso["dacte_tipo"] in texto
    if caso["modal"] != "01":
        assert caso["dacte_modal"][1] in texto
        for valor in caso["detalhes"].values():
            assert valor in texto


@pytest.mark.usefixtures("endpoints")
@pytest.mark.parametrize("nome", sorted(RECUSAS))
async def test_recusa_local_do_tipo_ou_modal_nao_grava_e_nao_chama_a_rede(
    nome,
    cliente,
    tenant_pronto,
    autorizador,
    sessao_db,
) -> None:
    corpo_de, trecho = RECUSAS[nome]

    resposta = await _emitir(cliente, tenant_pronto["cabecalho"], corpo_de())

    assert resposta.status_code == 422, resposta.text
    assert trecho in resposta.text, resposta.text
    assert autorizador.enviados == []
    assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 0

    # Nada foi gasto: o mesmo número sai, depois, com o pedido corrigido.
    valido = await _emitir(cliente, tenant_pronto["cabecalho"], pedido(**IDENTIDADE))
    assert valido.status_code == 200, valido.text
