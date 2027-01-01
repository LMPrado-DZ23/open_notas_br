"""DABPE (`app.danfe.bpe`) pelo MOC BP-e 1.00b, Anexo II: o conteúdo de cada divisão sai do XML, as marcas de
homologação e de contingência são as do §2.2.10 e o protocolo é suprimido na contingência (§2.2.7). Sem banco.
"""

from __future__ import annotations

import io
from datetime import timedelta

import pytest
from app.bpe import gerador
from app.bpe.pedido import ContingenciaBPeIn, DocumentoBPeIn, EmitenteBPeIn, conferir
from app.certificates.cofre import CertificadoA1
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.bpe import extrair_dabpe, moeda
from app.danfe.comum import InfoContingencia
from lxml import etree
from pypdf import PdfReader

from tests import bpe_comum as c
from tests.test_fase2_certificado import SENHA, gerar_pfx

NS = c.NS


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _xml(
    certificado,
    documento: dict | None = None,
    *,
    ambiente: str = "2",
    contingencia: dict | None = None,
    momento=c.MOMENTO,
) -> bytes:
    emit = EmitenteBPeIn.model_validate(c.emitente())
    doc = DocumentoBPeIn.model_validate(documento or c.documento())
    cont = ContingenciaBPeIn.model_validate(contingencia) if contingencia else None
    totais = conferir(emit, doc, dh_emissao=momento, ambiente="homologacao", contingencia=cont)
    identificacao = gerador.Identificacao(
        serie=1,
        numero=42,
        cbp="12345678",
        ambiente=ambiente,
        dh_emissao=momento,
        contingencia=cont,
    )
    return gerador.gerar_assinado(emit, doc, identificacao, totais, certificado, cuf="43")[1]


def _com_protocolo(xml: bytes, *, cstat: str = "100", tp_amb: str = "2") -> bytes:
    raiz = etree.fromstring(xml)
    chave = raiz.find(f"{{{NS}}}infBPe").get("Id")[3:]
    proc = etree.Element(f"{{{NS}}}bpeProc", nsmap={None: NS}, versao="1.00")
    proc.append(raiz)
    proc.append(
        etree.fromstring(
            c.prot_bpe(chave, cstat=cstat, tp_amb=tp_amb).replace(
                "<protBPe", f'<protBPe xmlns="{NS}"', 1
            )
        )
    )
    return etree.tostring(proc)


def _texto(pdf: bytes) -> str:
    paginas = PdfReader(io.BytesIO(pdf)).pages
    return " ".join(" ".join(pagina.extract_text().split()) for pagina in paginas)


def test_campos_das_divisoes(certificado) -> None:
    documento = c.documento()
    documento["agencia"] = {
        "xNome": "AGENCIA DE VIAGENS",
        "CNPJ": "11444777000161",
        "enderAgencia": {
            "xLgr": "RUA A",
            "nro": "10",
            "xBairro": "CENTRO",
            "cMun": c.PORTO_ALEGRE,
            "UF": "RS",
        },
    }
    documento["ide"]["modal"] = "4"
    conexao = c.EMBARQUE + timedelta(hours=2)
    documento["infViagem"] = [
        c.viagem(tpTrecho="2", prefixo="TREM-1"),
        c.viagem(tpTrecho="3", dhConexao=conexao.isoformat(), poltrona=None, plataforma=None),
    ]
    documento["infValorBPe"].update(
        {
            "vDesconto_cents": 1000,
            "vPgto_cents": 7500,
            "vTroco_cents": 0,
            "tpDesconto": "03",
            "xDesconto": "Estudante",
        }
    )
    documento["pag"] = [{"tPag": "99", "xPag": "VALE VIAGEM", "vPag_cents": 7500}]
    documento["infAdic"] = {"infAdFisco": "Mensagem do fisco", "infCpl": "Boa viagem"}

    dados = extrair_dabpe(_com_protocolo(_xml(certificado, documento)))

    assert dados.numero == "42" and dados.serie == "1" and dados.emissao == "15/12/2026 10:00:00"
    assert (
        dados.emitente_cnpj == "11.222.333/0001-81" and dados.agencia_cnpj == "11.444.777/0001-61"
    )
    assert dados.protocolo == c.PROTOCOLO and dados.data_autorizacao == "15/12/2026 10:00:05"
    primeiro, conexao_trecho = dados.trechos
    # O XML não tem município por trecho (Anexo I, campos 99 a 111): a origem e o destino são os da viagem
    # (`ide`), impressos uma vez, e nenhum trecho diz ir da origem ao destino finais.
    assert (dados.origem, dados.destino) == ("Porto Alegre / RS", "Caxias do Sul / RS")
    assert (primeiro.origem, primeiro.destino, conexao_trecho.origem) == ("", "", "")
    assert (primeiro.data, primeiro.horario, primeiro.poltrona) == ("16/12/2026", "10:00", "12")
    assert primeiro.tipo == "CONVENCIONAL COM SANITÁRIO" and not primeiro.conexao
    assert (
        conexao_trecho.conexao
        and conexao_trecho.horario == "12:00"
        and conexao_trecho.poltrona == ""
    )
    assert dados.componentes == [("TARIFA", "80,00"), ("PEDÁGIO", "5,00")]
    assert (dados.valor_total, dados.desconto, dados.a_pagar) == ("85,00", "10,00", "75,00")
    assert dados.pagamentos == [("VALE VIAGEM", "75,00")] and dados.valor_pago == "75,00"
    assert dados.passageiro == "PASSAGEIRO: DOC: RG 1234567890 PASSAGEIRO TESTE"
    assert dados.tipo_desconto == "Estudante"
    assert (
        dados.mensagem_fiscal == "Mensagem do fisco" and dados.mensagem_contribuinte == "Boa viagem"
    )
    texto = _texto(
        gerar_representacao("bpe", _com_protocolo(_xml(certificado, documento)), formato="dabpe")
    )
    for trecho in (
        "CONEXÃO",
        "TIPO DE DESCONTO: ESTUDANTE",
        "AGENCIA DE VIAGENS",
        "Boa viagem",
        "4326 1211",
    ):
        assert trecho in texto, trecho
    # Destino da viagem uma vez só (antes, uma por trecho); Porto Alegre também é o endereço do emitente.
    assert texto.count("CAXIAS DO SUL (RS)") == 1


def test_viagem_de_um_trecho_traz_origem_e_destino_no_trecho(certificado) -> None:
    """Trecho normal (`tpTrecho` 1): a viagem é o trecho; a data e a hora são as do embarque (`dhEmb`, Anexo I
    campo 88 "Data e hora de embarque"; Anexo II §2.2.3 "Data: Data do embarque")."""
    documento = c.documento()
    documento["infPassagem"]["dhEmb"] = (c.EMBARQUE + timedelta(minutes=30)).isoformat()
    (trecho,) = extrair_dabpe(_xml(certificado, documento)).trechos
    assert (trecho.origem, trecho.destino) == ("Porto Alegre / RS", "Caxias do Sul / RS")
    assert (trecho.data, trecho.horario) == ("16/12/2026", "10:30")


def test_homologacao_marca_e_producao_autorizada_sem_aviso(certificado) -> None:
    homologacao = _texto(
        gerar_representacao("bpe", _com_protocolo(_xml(certificado)), formato="dabpe")
    )
    assert "EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO" in homologacao and "SEM VALOR FISCAL" in homologacao

    producao = _com_protocolo(_xml(certificado, ambiente="1"), tp_amb="1")
    texto = _texto(gerar_representacao("bpe", producao, formato="dabpe"))
    assert "SEM VALOR FISCAL" not in texto and "Protocolo de autorização: " in texto


def test_sem_protocolo_e_passageiro_nao_identificado(certificado) -> None:
    documento = c.documento()
    documento["infPassagem"]["infPassageiro"] = None
    documento["infPassagem"]["infPassageiro"] = {
        "xNome": "OUTRO NOME",
        "tpDoc": "5",
        "nDoc": "AB1",
        "xDoc": "CRACHA",
    }
    assinado = _xml(certificado, documento, ambiente="1")
    dados = extrair_dabpe(assinado)
    assert dados.passageiro == "PASSAGEIRO: DOC: CRACHA AB1 OUTRO NOME" and dados.protocolo == ""
    texto = _texto(gerar_representacao("bpe", assinado, formato="dabpe"))
    assert "SEM PROTOCOLO DE AUTORIZAÇÃO" in texto
    documento["infPassagem"]["infPassageiro"] = None
    assert extrair_dabpe(_xml(certificado, documento)).passageiro == "PASSAGEIRO NÃO IDENTIFICADO"


def test_contingencia_suprime_o_protocolo_e_marca_duas_vezes(certificado) -> None:
    contingencia = {"dhCont": c.MOMENTO.isoformat(), "xJust": "falha de comunicacao com a sefaz"}
    assinado = _xml(certificado, contingencia=contingencia)

    texto = _texto(gerar_representacao("bpe", assinado, formato="dabpe"))
    assert texto.count("EMITIDO EM CONTINGÊNCIA") >= 2 and "Pendente de autorização" in texto
    assert "Protocolo de autorização" not in texto

    via = _texto(
        gerar_representacao(
            "bpe",
            assinado,
            formato="dabpe",
            contingencia=InfoContingencia(via_estabelecimento=True),
        )
    )
    assert "Via do Estabelecimento" in via
    # Autorizado depois, o protocolo volta e a marca de contingência sai.
    autorizado = _texto(gerar_representacao("bpe", _com_protocolo(assinado), formato="dabpe"))
    assert (
        "Pendente de autorização" not in autorizado and "Protocolo de autorização: " in autorizado
    )


@pytest.mark.parametrize("autorizado", [True, False])
def test_via_do_estabelecimento_so_na_contingencia_pendente(certificado, autorizado) -> None:
    """Anexo II §2.2.7: a 2ª via é da contingência, "até que tenha sido transmitido e autorizado"; o pedido da
    via não marca um bilhete normal nem um da contingência já autorizado."""
    contingencia = {"dhCont": c.MOMENTO.isoformat(), "xJust": "falha de comunicacao com a sefaz"}
    xml = (
        _com_protocolo(_xml(certificado, contingencia=contingencia))
        if autorizado
        else _xml(certificado)
    )
    texto = _texto(
        gerar_representacao(
            "bpe", xml, formato="dabpe", contingencia=InfoContingencia(via_estabelecimento=True)
        )
    )
    assert "Via do Estabelecimento" not in texto


def test_exterior_codigos_sem_descricao_e_valores() -> None:
    from app.danfe.bpe import _data_e_hora, _local

    assert _local("9999999", "EX") == "EXTERIOR / EX"
    assert _local("1234567", "RS") == "1234567 / RS"
    assert _data_e_hora("sem data") == ("sem data", "")
    assert moeda("") == "" and moeda("1234567.5") == "1.234.567,50"


def test_xml_que_nao_e_bpe_e_recusado() -> None:
    with pytest.raises(ErroRepresentacao, match="BPe/infBPe"):
        extrair_dabpe(b'<bpeProc xmlns="http://www.portalfiscal.inf.br/bpe"/>')


def test_xml_sem_qr_code_sai_sem_a_imagem(certificado) -> None:
    raiz = etree.fromstring(_xml(certificado))
    raiz.remove(raiz.find(f"{{{NS}}}infBPeSupl"))
    pdf = gerar_representacao("bpe", etree.tostring(raiz), formato="dabpe")
    assert not PdfReader(io.BytesIO(pdf)).pages[0].images
    assert "Protocolo de autorização" in _texto(pdf)


@pytest.mark.parametrize(("codigo", "descricao"), [("10", "CAMA"), ("11", "MICRO-ÔNIBUS")])
def test_tipos_de_servico_da_nt_2021_001(certificado, codigo, descricao) -> None:
    """NT BP-e 2021.001 §3: tpServ 10 (Cama) e 11 (Micro-ônibus)."""
    documento = c.documento(infViagem=[c.viagem(tpServ=codigo)])
    (trecho,) = extrair_dabpe(_xml(certificado, documento)).trechos
    assert trecho.tipo == descricao


def _documento_com_ibscbs(*, ha_incidencia: bool) -> tuple[dict, object]:
    from datetime import datetime, timedelta, timezone

    momento = (
        datetime(2027, 3, 1, 0, 0, tzinfo=timezone(timedelta(hours=-3)))
        if ha_incidencia
        else c.MOMENTO
    )
    embarque = (momento + timedelta(days=2)).isoformat()
    documento = c.documento()
    documento["infPassagem"]["dhEmb"] = embarque
    documento["infViagem"][0]["dhViagem"] = embarque
    documento["imp"]["IBSCBS"] = c.ibscbs_de_2027() if ha_incidencia else c.ibscbs()
    # NT 2027.001 v1.00 §6: até 28/02/2027 vTotDFe = vBP; de 01/03/2027 em diante vBP - vDesconto + vIBS + vCBS (8 + 884 centavos).
    documento["imp"]["vTotDFe_cents"] = 9392 if ha_incidencia else 8500
    return documento, momento


def test_ibs_cbs_por_fora_imprime_os_dois_e_o_total_do_df_e_com_rotulo_proprio(certificado) -> None:
    """O MOC BP-e 1.00b (Anexo II §2.2.4) só tem o valor total dos componentes; nenhuma norma versionada trata do
    papel com IBS e CBS por fora. O "VALOR TOTAL" segue o MOC (`vBP`) e, quando `vTotDFe` difere dele, o DABPE
    imprime também IBS, CBS e o total do DF-e com rótulo próprio (docs/DECISOES.md)."""
    documento, momento = _documento_com_ibscbs(ha_incidencia=True)
    xml = _com_protocolo(_xml(certificado, documento, momento=momento))

    dados = extrair_dabpe(xml)
    texto = _texto(gerar_representacao("bpe", xml, formato="dabpe"))

    assert dados.valor_total == "85,00"
    assert (dados.ibs, dados.cbs, dados.total_dfe) == ("0,08", "8,84", "93,92")
    for trecho in ("Valor total R$", "IBS R$", "CBS R$", "TOTAL DO DF-E (COM IBS E CBS) R$"):
        assert trecho in texto, trecho
    assert "93,92" in texto and "8,84" in texto and "0,08" in texto


def test_antes_da_incidencia_o_total_do_df_e_e_o_do_moc_e_nada_a_mais_e_impresso(
    certificado,
) -> None:
    documento, momento = _documento_com_ibscbs(ha_incidencia=False)
    xml = _com_protocolo(_xml(certificado, documento, momento=momento))

    dados = extrair_dabpe(xml)

    assert (dados.ibs, dados.cbs, dados.total_dfe) == ("", "", "")
    assert "TOTAL DO DF-E" not in _texto(gerar_representacao("bpe", xml, formato="dabpe"))


def test_sem_ibscbs_o_dabpe_e_o_do_moc(certificado) -> None:
    xml = _com_protocolo(_xml(certificado))
    dados = extrair_dabpe(xml)
    assert (dados.ibs, dados.cbs, dados.total_dfe) == ("", "", "")


def test_ibscbs_sem_vtotdfe_nao_imprime_o_total_do_df_e(certificado) -> None:
    documento, momento = _documento_com_ibscbs(ha_incidencia=True)
    raiz = etree.fromstring(_xml(certificado, documento, momento=momento))
    imp = raiz.find(f"{{{NS}}}infBPe/{{{NS}}}imp")
    imp.remove(imp.find(f"{{{NS}}}vTotDFe"))
    dados = extrair_dabpe(_com_protocolo(etree.tostring(raiz)))
    assert (dados.ibs, dados.cbs, dados.total_dfe) == ("", "", "")
