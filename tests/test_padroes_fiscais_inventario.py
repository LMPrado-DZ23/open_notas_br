"""Nenhum dado fiscal sai no documento sem o emissor ter dito.

Duas provas: pela rota, o campo que tinha padrão inventado é 422 com o nome dele e nada é gravado nem enviado; e, no
código, todo padrão literal de esquema e todo literal que um gerador escreve está na lista abaixo, com o motivo. Padrão
novo reprova até alguém recusar o campo ou escrever aqui a fonte que o autoriza.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from app.contrato_v2.pedido import hash_canonico
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.vendas import Venda
from app.nfe.base import ErroDeNFe
from app.nfe.eventos_rtc import ErroEventoRTC, montar_evento
from app.nfe.gerador import gerar_nfe
from app.nfe.pedido import PedidoNfeIn, montar_nota
from lxml import etree
from pydantic import ValidationError
from sqlalchemy import func, select

from tests import bpe_variantes, nf3e_comum
from tests import test_transportes_repeticao as repeticao
from tests.contrato_v2_comum import cabecalho
from tests.contrato_v2_comum import pedido as pedido_v2
from tests.contrato_v2_transportes_comum import emitir as emitir_transporte
from tests.contrato_v2_transportes_comum import pedido as pedido_transporte
from tests.nfe_comum import autorizar_enviado
from tests.test_nfe_emissao_servico import PEDIDO
from tests.test_vendas import REGRA_NFE_PAGAMENTO, _pagar, _registrar, _regras, venda

NS = "{http://www.portalfiscal.inf.br/nfe}"

# ---------------------------------------------------------------------------- inventário

RAIZ = Path(__file__).resolve().parent.parent / "app"
PASTAS = (
    *("bpe", "contrato_v2", "cte", "cteos", "ctesimp", "dce", "dfe_servicos", "mdfe", "nf3e", "nfag", "nfcom"),
    *("nfe", "nfgas", "nfse", "rtc"),
)  # fmt: skip

IDENTIDADE = "qual documento, ambiente, série ou forma de emissão: escolha do serviço, não conteúdo"
DO_MODELO = "valor único do modelo no leiaute oficial: não há outro a declarar"
PROCESSO = "identifica o programa emissor (procEmi 0, verProc), que é este motor"
IMPRESSAO = "tpImp 1 (retrato): forma do documento auxiliar, não é dado fiscal"
AUSENCIA = (
    "zero de valor acessório não informado: a tag sai zerada ou não sai, como o leiaute manda"
)
TOTAL = "total conferido com a soma dos itens: zero que não fecha é recusado"
MARCADOR = "indicador que o XSD só aceita com este valor; a tag só sai quando o pedido a traz"
EVENTO = "descEvento literal do XSD do evento"
TECNICO = "protocolo, codificação ou resposta da API: não vai para o documento"
CALCULO = "parâmetro de simulação tributária: não emite documento"
SO_NFCE = "MOC 7.0, Anexo I: 706, 715, 716, 717 e 753 impõem o valor à NFC-e"
NFSE = (
    "ONB-120: a declaração vem no pedido da NFS-e, entrega do lote que está em app/nfse; até lá o valor segue o "
    "Anexo I da DPS (1 tributável, 1 não retido, 0 sem regime especial) e está em docs/DECISOES.md"
)

QUEM_EMITE = "sem `tpEmit`, o emitente é o prestador, como o contrato diz; quem importa serviço declara 2 ou 3"

#: `arquivo:Classe.campo=valor`, `arquivo:<tag>=valor` ou `arquivo:expressão=valor` -> por que fica.
MANTIDOS: dict[str, str] = {
    "cte/comum.py:Icms*.grupo=*": "nome do grupo do XSD que a própria classe representa",
    "cte/eventos_prestacao.py:<descEvento>=*": EVENTO,
    "cte/eventos_prestacao.py:<indDesacordoOper>=1": MARCADOR,
    "cte/gerador.py:<indAlteraToma>=1": MARCADOR,
    "ctesimp/gerador.py:<indAlteraToma>=1": MARCADOR,
    "cte/ibscbs.py:<indDoacao>=1": MARCADOR,
    "mdfe/gerador.py:<indCarregaPosterior>=1": MARCADOR,
    "mdfe/gerador.py:<indPrestacaoParcial>=1": MARCADOR,
    "mdfe/rodoviario.py:<indAltoDesemp>=1": MARCADOR,
    "mdfe/rodoviario.py:<indAntecipaAdiant>=1": MARCADOR,
    "*:<mod>=*": DO_MODELO,
    "*:*.mod=*": DO_MODELO,
    "*:<procEmi>=0": PROCESSO,
    "*:<verProc>=*": PROCESSO,
    "*.ver_aplic=notasbr-1.0": PROCESSO,
    "*.formato_impressao=1": IMPRESSAO,
    "*.tpImp=1": IMPRESSAO,
    "*.ambiente=*": IDENTIDADE,
    "*.serie=1": IDENTIDADE,
    "*.serie_dps=1": IDENTIDADE,
    "*.proximo_numero_dps=1": IDENTIDADE,
    "*.serie_rps_padrao=1": IDENTIDADE,
    "nfse/emissao_municipal.py:config.serie_dps=1": IDENTIDADE,
    "*.tipo_emissao=1": IDENTIDADE,
    "*.tpEmis=1": IDENTIDADE,
    "nf3e/gerador.py:Identidade.tp_emis=1": IDENTIDADE,
    "nf3e/gerador.py:Identidade.n_site_autoriz=0": "nSiteAutoriz 0: site único do autorizador (MOC NF3e, chave)",
    "*.modelo=55": IDENTIDADE,
    "*.modelo=65": IDENTIDADE,
    "*.versao_qrcode=3": "QR Code v3 da NT 2025.001, aceito em todas as UFs; forma, não conteúdo",
    "cteos/gerador.py:<modal>=01": "MOC CT-e 4.00, modelo 67: rodoviário é o modal do contrato",
    "mdfe/gerador.py:<modal>=1": "o contrato só tem `modal_rodoviario`, obrigatório: é o modal que o pedido declara",
    "mdfe/gerador.py:DadosMDFe.unidade_carga=01": (
        "o contrato declara que `peso` é em quilogramas (cUnid 01) quando o pedido não traz `unidade_carga`"
    ),
    "nfe/gerador.py:<cEAN>=SEM GTIN": "MOC 7.0, I03: literal do produto sem GTIN; o contrato não tem GTIN e diz isso",
    "nfe/gerador.py:<cEANTrib>=SEM GTIN": "MOC 7.0, I12: idem",
    "nfe/gerador.py:<indTot>=1": "o contrato v1 soma todo item no total, e o XML diz o que o motor somou",
    "nfe/gerador.py:<CST>=00": "é o CST declarado: o ramo só existe com `cst` 00",
    "nfe/gerador.py:<modBC>=3": "a base que o v1 monta é o valor da operação (N13, 3)",
    "nfe/base.py:*=0": AUSENCIA,
    "nfe/pedido.py:*=0": AUSENCIA,
    "contrato_v2/pedido.py:ItemV2In.vDesc_cents=0": AUSENCIA,
    "contrato_v2/tributos_venda_schemas.py:*DaVendaIn.v*_cents=0": AUSENCIA,
    "contrato_v2/tributos_venda.py:detalhe.get('regra')=*": TECNICO,
    "contrato_v2/nfse.py:InfDpsIn.tpEmit=1": QUEM_EMITE,
    "nfse/pedido_v2.py:documento.get('tpEmit')=1": QUEM_EMITE,
    "nfe/pedido.py:PedidoNfceIn.*": SO_NFCE,
    "nfse/dps.py:*": NFSE,
    "nfse/servico.py:*": NFSE,
    "nfse/abrasf204/driver.py:*": TECNICO,
    "nfe/nfeproc_verificacao.py:*": TECNICO,
    "api/v1/fretes.py:*": TECNICO,
    "api/v1/integra_contador.py:*": TECNICO,
    "api/v1/nfe_emissao.py:NfeStatusOut.observacao=*": TECNICO,
    "*Out.*=0": TECNICO,
    "nf3e/consulta.py:Situacao.ilegiveis=0": TECNICO,
    "nfse/transport.py:ResultadoHTTP.conteudo=*": TECNICO,
    "nfe/dfe_repositorio.py:ResumoPersistencia.lacunas_total=0": TECNICO,
    "dfe_servicos/ibscbs.py:Tot*=0": TOTAL,
    "nfag/pedido.py:RetTribTotIn.*=0": TOTAL,
    "nfgas/pedido.py:*TotIn.*=0": TOTAL,
    "nfgas/pedido.py:*TotNFGasIn.*=0": TOTAL,
    "*.sequencia=1": "nSeqEvento 1: o primeiro evento da série, numerado pelo serviço",
    "api/v1/tributario.py:*": CALCULO,
}


def _valor(no: ast.expr) -> str | None:
    if isinstance(no, ast.Call):
        nome = ast.unparse(no.func).rsplit(".", 1)[-1]
        if nome == "Decimal" and no.args:
            return _valor(no.args[0])
        if nome in ("Field", "field"):
            padrao = next((k.value for k in no.keywords if k.arg == "default"), None)
            return _valor(padrao) if padrao is not None else None
    if isinstance(no, ast.Constant) and not isinstance(no.value, bool):
        return str(no.value) if no.value not in (None, "", ...) else None
    return None


def padroes(fonte: str, arquivo: str) -> Iterator[str]:
    """Padrão literal de campo de classe, literal escrito numa tag e `str(x or "literal")`."""
    for no in ast.walk(ast.parse(fonte)):
        if isinstance(no, ast.ClassDef):
            for campo in no.body:
                if isinstance(campo, ast.AnnAssign) and campo.value is not None:
                    valor = _valor(campo.value)
                    if valor is not None:
                        yield f"{arquivo}:{no.name}.{ast.unparse(campo.target)}={valor}"
        elif isinstance(no, ast.Call):
            nome = ast.unparse(no.func).rsplit(".", 1)[-1]
            if nome in ("_sub", "sub", "_el") and len(no.args) >= 3:
                valor = _valor(no.args[2])
                if valor is not None:
                    yield f"{arquivo}:<{ast.literal_eval(no.args[1])}>={valor}"
            if nome == "str" and no.args and isinstance(no.args[0], ast.BoolOp):
                valor = _valor(no.args[0].values[-1])
                if valor is not None:
                    yield f"{arquivo}:{ast.unparse(no.args[0].values[0])}={valor}"


def _do_repositorio() -> set[str]:
    arquivos = [
        *(a for pasta in PASTAS for a in (RAIZ / pasta).rglob("*.py")),
        *(a for versao in ("v1", "v2") for a in (RAIZ / "api" / versao).glob("*.py")),
        RAIZ / "tenants" / "schemas.py",
    ]
    return {
        achado
        for a in arquivos
        for achado in padroes(a.read_text(encoding="utf-8"), a.relative_to(RAIZ).as_posix())
    }


def _casa(padrao: str, achado: str) -> bool:
    """`*` casa qualquer trecho; o resto é literal (o `fnmatch` leria `[` como classe)."""
    partes = padrao.split("*")
    if len(partes) == 1:
        return padrao == achado
    if not achado.startswith(partes[0]) or not achado.endswith(partes[-1]):
        return False
    posicao = len(partes[0])
    for parte in partes[1:-1]:
        achou = achado.find(parte, posicao)
        if achou < 0:
            return False
        posicao = achou + len(parte)
    return posicao <= len(achado) - len(partes[-1])


def test_todo_padrao_fiscal_do_codigo_tem_motivo_escrito() -> None:
    achados = _do_repositorio()
    sem_motivo = sorted(a for a in achados if not any(_casa(p, a) for p in MANTIDOS))
    assert sem_motivo == [], (
        "padrão que vira conteúdo sem o emissor ter dito: recuse ou cite a fonte"
    )
    sobra = sorted(p for p in MANTIDOS if not any(_casa(p, a) for a in achados))
    assert sobra == [], "entrada da lista que não existe mais no código"


def test_o_inventario_ve_cada_forma_de_padrao() -> None:
    fonte = """
class EnderecoIn(X):
    logradouro: str = Field(default="RUA A", max_length=60)
    aliquota: Decimal = Decimal("12")
    serie: int = 1
    livre: str | None = None
    sim: bool = True
def f():
    _sub(pai, "xPed", "FIXO")
    g(str(extra.get("x") or "1"))
"""
    assert set(padroes(fonte, "x.py")) == {
        "x.py:EnderecoIn.logradouro=RUA A",
        "x.py:EnderecoIn.aliquota=12",
        "x.py:EnderecoIn.serie=1",
        "x.py:<xPed>=FIXO",
        "x.py:extra.get('x')=1",
    }


# ---------------------------------------------------------------------------- pela rota


def _sem(corpo: dict[str, Any], caminho: str) -> dict[str, Any]:
    novo = copy.deepcopy(corpo)
    *pais, campo = caminho.split(".")
    alvo: Any = novo
    for parte in pais:
        alvo = alvo[int(parte)] if parte.isdigit() else alvo[parte]
    del alvo[campo]
    return novo


async def _nada(sessao_db) -> None:
    for modelo in (FiscalDocument, Invoice, DocumentoV2):
        assert await sessao_db.scalar(select(func.count()).select_from(modelo)) == 0


def _campo_citado(resposta, caminho: str) -> bool:
    return caminho.rsplit(".", 1)[-1] in json.dumps(resposta.json(), ensure_ascii=False)


@pytest.mark.parametrize("campo", ["logradouro", "numero", "bairro"])
@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_mdfe_sem_o_endereco_do_emitente_e_422_e_nada_sai(
    versao, campo, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = repeticao.ROTAS["mdfe"]
    autorizador = await repeticao._preparar(rota, sessao_db, transporte_falso)
    if versao == "v1":
        resposta = await cliente.post(
            rota.caminho,
            json=_sem(rota.corpo(), f"emitente.{campo}"),
            headers=tenant_pronto["cabecalho"],
        )
    else:
        corpo = _sem(pedido_transporte("mdfe"), f"emitente.{campo}")
        resposta = await emitir_transporte(cliente, tenant_pronto, "mdfe", corpo)
    assert resposta.status_code == 422 and _campo_citado(resposta, campo), resposta.text
    assert autorizador.chamadas == 0
    await _nada(sessao_db)


NFE_V1 = (
    *("natureza_operacao", "tipo_operacao", "finalidade", "consumidor_final", "presenca", "forma_pagamento"),
    *("modalidade_frete", "destinatario.indicador_ie"),
    *(f"itens.0.{c}" for c in ("codigo", "origem", "cst", "aliquota_icms", "valor_icms", "pis", "cofins")),
)  # fmt: skip


@pytest.mark.parametrize("campo", NFE_V1)
async def test_nfe_v1_sem_a_declaracao_e_422_e_nada_sai(
    campo, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    transporte_falso["impl"] = None
    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=_sem(PEDIDO, campo),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "padrao-fiscal-0001"},
    )
    assert resposta.status_code == 422 and _campo_citado(resposta, campo), resposta.text
    await _nada(sessao_db)


NFE_V2 = (
    *("natOp", "tpNF", "finNFe", "indFinal", "indPres", "transp", "pag"),
    *("destinatario.indIEDest", "itens.0.indTot"),
)


@pytest.mark.parametrize("campo", NFE_V2)
async def test_nfe_v2_sem_a_declaracao_e_422_e_nada_sai(
    campo, cliente, tenant_pronto, sessao_db
) -> None:
    corpo = _sem(pedido_v2(), campo)
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert resposta.status_code == 422 and _campo_citado(resposta, campo), resposta.text
    await _nada(sessao_db)


def test_bpe_ta_nf3e_e_config_fiscal_nao_presumem() -> None:
    from app.api.v1.nf3e import NF3eEmissaoIn
    from app.bpe.pedido_ta import IdeTAIn
    from app.tenants.schemas import TenantFiscalConfigIn

    ide = bpe_variantes.pedido("ta")["documento"]["ide"]
    nf3e = nf3e_comum.pedido()
    config = {"municipio_ibge": "5208707", "simples_nacional": False, "regime_tributario": 3}
    for modelo, corpo, campo in (
        (IdeTAIn, ide, "tpBPe"),
        (IdeTAIn, ide, "tpCompra"),
        (NF3eEmissaoIn, nf3e, "finNF3e"),
        (TenantFiscalConfigIn, config, "simples_nacional"),
        (TenantFiscalConfigIn, config, "regime_tributario"),
    ):
        modelo.model_validate(corpo)
        with pytest.raises(ValidationError) as erro:
            modelo.model_validate(_sem(corpo, campo))
        assert [e["loc"] for e in erro.value.errors()] == [(campo,)]


@pytest.mark.parametrize(
    ("tipo", "campo"),
    [
        *((t, c) for t in ("112120", "112130", "112140") for c in ("valor_ibs", "valor_cbs")),
        ("112130", "valor_ibs_estorno"),
        ("112130", "valor_cbs_estorno"),
    ],
)
def test_evento_rtc_sem_o_valor_recusa_em_vez_de_declarar_zero(tipo, campo) -> None:
    campos: dict[str, Any] = {
        "tipo": tipo,
        "chave": "35261111222333000181550010000000011000000010",
        "cnpj": "11222333000181",
        "uf": "SP",
        "ambiente": "2",
        "numero_item": "1",
        "quantidade": "1",
        "unidade": "UN",
        "valor_ibs": "0",
        "valor_cbs": "0",
        "valor_ibs_estorno": "0",
        "valor_cbs_estorno": "0",
    }
    montar_evento(**campos)
    with pytest.raises(ErroEventoRTC, match=r"o evento exige v(IBS|CBS)"):
        montar_evento(**{**campos, campo: None})


# ---------------------------------------------------------------------------- o XML diz o que o pedido declarou


def _xml(**troca: Any) -> etree._Element:
    item = troca.pop("item", {})
    corpo = {**copy.deepcopy(PEDIDO), **troca}
    corpo["itens"][0].update(item)
    return etree.fromstring(gerar_nfe(montar_nota(PedidoNfeIn.model_validate(corpo))))


def test_nfe_v1_escreve_as_declaracoes_e_os_totais_dos_tributos() -> None:
    raiz = _xml(
        natureza_operacao="Devolucao interna",
        tipo_operacao="0",
        forma_pagamento="05",
        modalidade_frete="3",
        item={
            "origem": "2",
            "aliquota_icms": "17",
            "valor_icms": "1.70",
            "pis": {"cst": "01", "aliquota": "1.65", "valor": "0.17"},
            "cofins": {"cst": "99", "aliquota": "7.6", "valor": "0.76"},
        },
    )

    def t(caminho: str) -> str | None:
        return raiz.findtext(".//" + "/".join(NS + p for p in caminho.split("/")))

    assert {c: t(c) for c in ("natOp", "tpNF", "finNFe", "indFinal", "indPres")} == {
        "natOp": "Devolucao interna",
        "tpNF": "0",
        "finNFe": "1",
        "indFinal": "1",
        "indPres": "1",
    }
    assert (t("tPag"), t("modFrete"), t("dest/indIEDest")) == ("05", "3", "9")
    assert (t("ICMS00/orig"), t("ICMS00/pICMS"), t("ICMS00/vICMS")) == ("2", "17.00", "1.70")
    assert (t("PISAliq/CST"), t("PISAliq/pPIS"), t("PISAliq/vPIS")) == ("01", "1.6500", "0.17")
    assert (t("COFINSOutr/CST"), t("COFINSOutr/pCOFINS"), t("COFINSOutr/vBC")) == (
        *("99", "7.6000"),
        "10.00",
    )
    assert [t(f"ICMSTot/{c}") for c in ("vBC", "vICMS", "vPIS", "vCOFINS")] == [
        *("10.00", "1.70"),
        *("0.17", "0.76"),
    ]


@pytest.mark.parametrize(
    "contribuicao",
    [
        {"cst": "01"},
        {"cst": "01", "aliquota": "1.65"},
        {"cst": "99", "valor": "1"},
        {"cst": "07", "aliquota": "0", "valor": "0"},
        {"cst": "03", "aliquota": "1", "valor": "1"},
    ],
)
def test_pis_e_cofins_incoerentes_com_o_grupo_sao_recusados(contribuicao) -> None:
    for campo in ("pis", "cofins"):
        with pytest.raises(ValidationError):
            _xml(item={campo: contribuicao})


def test_cst_que_o_v1_nao_monta_e_recusado_em_vez_de_sair_como_00() -> None:
    with pytest.raises(ValidationError, match="cst"):
        _xml(item={"cst": "40"})


def test_dominio_da_nfe_recusa_nota_sem_declaracao() -> None:
    nota = montar_nota(PedidoNfeIn.model_validate(PEDIDO))
    nota.presenca = None
    nota.itens[0].pis = None
    nota.itens[0].valor_icms = None
    assert nota.destinatario is not None
    nota.destinatario.ind_ie_dest = None
    with pytest.raises(ErroDeNFe) as erro:
        gerar_nfe(nota)
    assert str(erro.value) == (
        "sem declaração do emissor: presenca, itens[1].pis, itens[1].valor_icms, destinatario.indicador_ie"
    )


# ---------------------------------------------------------------------------- o que já estava gravado

CHAVE = "idem-formato-antigo-0001"


def _impressao_antiga(rota: str, corpo: dict[str, Any]) -> str:
    texto = json.dumps(corpo, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(f"{rota}\n{texto}".encode()).hexdigest()


async def test_nfe_v1_gravada_no_formato_antigo_e_reconhecida_pela_mesma_chave(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    """O pedido antigo só tinha emitente, destinatário e o item sem declarações: repetido com elas, é o mesmo pedido."""
    from app.api.v1.nfe_emissao import ROTA_EMITIR

    transporte_falso["impl"] = autorizar_enviado
    cab = {**tenant_pronto["cabecalho"], "Idempotency-Key": CHAVE}
    # O que o gerador antigo escrevia em todo item, agora declarado.
    zerada = {"cst": "01", "aliquota": "0", "valor": "0"}
    item = {**PEDIDO["itens"][0], "pis": zerada, "cofins": zerada}
    corpo = {**PEDIDO, "natureza_operacao": "VENDA DE MERCADORIA", "itens": [item]}
    primeira = await cliente.post("/v1/nfe/emitir", json=corpo, headers=cab)
    assert primeira.status_code == 201, primeira.text

    antigo = {
        "emitente": PEDIDO["emitente"],
        "destinatario": _sem(PEDIDO["destinatario"], "indicador_ie"),
        "itens": [
            {
                c: item[c]
                for c in ("descricao", "ncm", "cfop", "unidade", "quantidade", "valor_unitario")
            }
        ],
    }
    fatura = await sessao_db.scalar(select(Invoice))
    fatura.payload = {**fatura.payload, "hash": _impressao_antiga(ROTA_EMITIR, antigo)}
    await sessao_db.commit()

    async def proibido(**_: Any) -> bytes:
        raise AssertionError("a repetição não envia")

    transporte_falso["impl"] = proibido
    repetida = await cliente.post("/v1/nfe/emitir", json=corpo, headers=cab)
    assert repetida.status_code in (200, 201), repetida.text
    assert (repetida.json()["chave"], repetida.json()["ja_existia"]) == (
        primeira.json()["chave"],
        True,
    )
    # Sem declaração, a nota saiu com valores fixos: declarar outro é outro documento, e não o de então.
    outras_no_item = ({"origem": "1"}, {"pis": {"cst": "07"}}, {"cofins": {"cst": "07"}})
    outras = (
        {"tipo_operacao": "0"},
        {"forma_pagamento": "05"},
        {"destinatario": {**corpo["destinatario"], "indicador_ie": "2"}},
        *({"itens": [{**item, **o}]} for o in outras_no_item),
    )
    for outra in outras:
        conflito = await cliente.post("/v1/nfe/emitir", json={**corpo, **outra}, headers=cab)
        assert conflito.status_code == 409, (outra, conflito.text)
        assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    outra = {**corpo, "natureza_operacao": "Remessa"}
    conflito = await cliente.post("/v1/nfe/emitir", json=outra, headers=cab)
    assert conflito.status_code == 409, conflito.text
    sem = await cliente.post("/v1/nfe/emitir", json=antigo, headers=cab)
    assert sem.status_code == 422


async def test_nfe_v1_nova_confere_as_declaracoes_na_repeticao(
    cliente, tenant_pronto, transporte_falso
) -> None:
    """A tolerância é só com o registro antigo: no novo, mudar uma declaração é outro pedido."""
    transporte_falso["impl"] = autorizar_enviado
    cab = {**tenant_pronto["cabecalho"], "Idempotency-Key": CHAVE}
    assert (await cliente.post("/v1/nfe/emitir", json=PEDIDO, headers=cab)).status_code == 201
    for outra in ({"tipo_operacao": "0"}, {"forma_pagamento": "05"}, {"modalidade_frete": "3"}):
        resposta = await cliente.post("/v1/nfe/emitir", json={**PEDIDO, **outra}, headers=cab)
        assert resposta.status_code == 409, resposta.text


def test_nfce_so_repete_a_impressao_antiga_com_o_pagamento_que_saia_fixo() -> None:
    from app.core.idempotencia_corpo import impressao
    from app.nfe.pedido import PedidoNfceIn

    zerada = {"cst": "01", "aliquota": "0", "valor": "0"}
    item = PEDIDO["itens"][0]
    corpo = {**PEDIDO, "itens": [{**item, "pis": zerada, "cofins": zerada}]}
    corpo["natureza_operacao"] = "VENDA DE MERCADORIA"
    antiga = _impressao_antiga(
        "x",
        {
            "emitente": PEDIDO["emitente"],
            "destinatario": _sem(PEDIDO["destinatario"], "indicador_ie"),
            "itens": [
                {
                    c: item[c]
                    for c in ("descricao", "ncm", "cfop", "unidade", "quantidade", "valor_unitario")
                }
            ],
        },
    )
    assert impressao("x", PedidoNfceIn(**corpo)).anterior == antiga
    outro = PedidoNfceIn(**{**corpo, "forma_pagamento": "05"})
    assert impressao("x", outro).anterior != antiga


async def test_nfe_v2_gravada_no_formato_antigo_e_reconhecida_pela_referencia(
    cliente, tenant_pronto, sessao_db
) -> None:
    from app.contrato_v2.numeracao import PedidoV2NumeradoIn, representacao_canonica

    corpo = pedido_v2()
    cab = cabecalho(tenant_pronto["cabecalho"], corpo)
    primeira = await cliente.post("/v2/nfe/documentos", json=corpo, headers=cab)
    assert primeira.status_code == 201, primeira.text
    antigo = representacao_canonica(
        PedidoV2NumeradoIn.model_validate(corpo).model_dump(mode="json")
    )
    antigo |= {"transp": None, "pag": None}
    antigo["destinatario"] = {**antigo["destinatario"], "indIEDest": None}  # type: ignore[dict-item]
    registro = await sessao_db.scalar(select(DocumentoV2))
    registro.hash_pedido = hash_canonico(antigo)
    await sessao_db.commit()

    repetida = await cliente.post("/v2/nfe/documentos", json=corpo, headers=cab)
    assert repetida.status_code == 200, repetida.text
    assert repetida.json()["chave"] == primeira.json()["chave"]
    for outra in (
        {"transp": {"modFrete": "0"}},
        {"pag": {"detPag": [{**corpo["pag"]["detPag"][0], "tPag": "05"}]}},
        {"destinatario": {**corpo["destinatario"], "indIEDest": "2"}},
    ):
        conflito = await cliente.post("/v2/nfe/documentos", json={**corpo, **outra}, headers=cab)
        assert conflito.status_code == 409, conflito.text


async def test_mdfe_v1_gravado_no_formato_antigo_e_reconhecido_pela_mesma_chave(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    from app.core.idempotencia_corpo import impressao
    from app.mdfe.schemas import EmitenteIn

    rota = repeticao.ROTAS["mdfe"]
    autorizador = await repeticao._preparar(rota, sessao_db, transporte_falso)
    corpo = rota.corpo()
    cab = {**tenant_pronto["cabecalho"], "Idempotency-Key": CHAVE}
    primeira = await cliente.post(rota.caminho, json=corpo, headers=cab)
    assert primeira.status_code == 200, primeira.text
    # O endereço dos testes é o padrão de então: na impressão antiga ele não aparecia.
    emitente = corpo["emitente"]
    sem_endereco = {
        k: v for k, v in emitente.items() if k not in ("logradouro", "numero", "bairro")
    }
    assert impressao("x", EmitenteIn(**emitente)).anterior == _impressao_antiga("x", sem_endereco)

    fatura = await sessao_db.scalar(select(Invoice))
    from app.api.v1.transportes_transmissao import MDFeTransmissaoIn

    fatura.payload = {
        **fatura.payload,
        "hash": impressao(fatura.payload["rota"], MDFeTransmissaoIn(**corpo)).anterior,
    }
    assert fatura.payload["hash"] != primeira.json().get("hash")
    await sessao_db.commit()
    repetida = await cliente.post(rota.caminho, json=corpo, headers=cab)
    assert repetida.status_code == 200 and repetida.json() == primeira.json(), repetida.text
    assert autorizador.chamadas == 1


async def test_venda_registrada_sem_a_declaracao_nao_emite_com_o_padrao_de_entao(
    cliente, tenant_pronto, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    await _regras(cliente, cab, REGRA_NFE_PAGAMENTO)
    corpo = venda()
    assert (await _registrar(cliente, cab, corpo)).status_code == 201
    registro = await sessao_db.scalar(select(Venda))
    registro.corpo = _sem(registro.corpo, "mercadoria.natOp")
    await sessao_db.commit()

    resposta = await _pagar(cliente, cab, corpo["referencia"])
    assert resposta.status_code == 422, resposta.text
    assert [d["campo"] for d in resposta.json()["detalhes"]] == ["mercadoria.natOp"]
    await _nada(sessao_db)
    sessao_db.expire_all()
    assert (await sessao_db.scalar(select(Venda))).estado == "aguardando_gatilho"
