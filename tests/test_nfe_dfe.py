"""Distribuição DF-e: pedido, retorno, descompressão e controle de NSU.

O que se prova, e por que cada item importa:

- **o pedido não é assinado**: o schema oficial não tem `ds:Signature`; a autenticação é o certificado no mTLS.
  Assinar produziria XML inválido;
- **NSU tem 15 dígitos com zeros à esquerda** (`pattern="[0-9]{15}"`): mandar `"0"` é recusado pelo XSD — foi o
  que a validação mostrou na primeira tentativa;
- **`cUFAutor` é código IBGE**, não sigla;
- **`docZip` é base64 de gzip**: descomprimir é obrigatório, e dado corrompido é ignorado sem derrubar o lote;
- **`cStat` 137/138/656** significam coisas diferentes: sem documento, com documento e consumo indevido (repetir
  piora o bloqueio);
- **`lacunas`** calcula o que faltou entre `ultNSU` e `maxNSU`, que é o que fecha NSU sem buraco.
"""

from __future__ import annotations

import base64
import gzip

import pytest
from app.nfe.dfe import (
    CSTAT_COM_DOCUMENTO,
    CSTAT_CONSUMO_INDEVIDO,
    CSTAT_SEM_DOCUMENTO,
    ResultadoDistDFe,
    descomprimir_doc_zip,
    interpretar_retorno,
    lacunas,
    montar_cons_chave,
    montar_cons_nsu,
    montar_dist_nsu,
)
from app.nfe.validacao import ErroValidacaoNFe
from lxml import etree

NS = "http://www.portalfiscal.inf.br/nfe"
CNPJ = "11222333000181"
CHAVE = "52261211222333000181550010000000011000000019"


def retorno(
    *,
    cstat: str = "138",
    ult_nsu: str = "000000000000010",
    max_nsu: str = "000000000000010",
    documentos: tuple[tuple[str, str, bytes], ...] = (),
) -> bytes:
    lote = ""
    if documentos:
        itens = "".join(
            f'<docZip NSU="{nsu}" schema="{schema}">'
            f"{base64.b64encode(gzip.compress(xml)).decode()}</docZip>"
            for nsu, schema, xml in documentos
        )
        lote = f"<loteDistDFeInt>{itens}</loteDistDFeInt>"
    return (
        f'<retDistDFeInt xmlns="{NS}" versao="1.01"><tpAmb>2</tpAmb><verAplic>AN_1.0</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Documento localizado</xMotivo>"
        f"<dhResp>2026-12-03T10:00:00-03:00</dhResp><ultNSU>{ult_nsu}</ultNSU>"
        f"<maxNSU>{max_nsu}</maxNSU>{lote}</retDistDFeInt>"
    ).encode()


class TestPedido:
    def test_dist_nsu_passa_no_schema(self) -> None:
        xml = montar_dist_nsu(
            cnpj=CNPJ,
            ult_nsu="10",
            uf="GO",
            ambiente="2",
        )
        raiz = etree.fromstring(xml)
        assert raiz.find(f"{{{NS}}}distNSU/{{{NS}}}ultNSU").text == "000000000000010"  # type: ignore[union-attr]

    def test_nsu_vira_15_digitos(self) -> None:
        """`pattern="[0-9]{15}"`: '0' cru é recusado pelo XSD, então o builder completa com zeros."""
        assert b"000000000000000" in montar_dist_nsu(
            cnpj=CNPJ,
            ambiente="2",
        )

    def test_nsu_grande_demais(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="15 dígitos"):
            montar_dist_nsu(
                cnpj=CNPJ,
                ult_nsu="1" * 16,
                ambiente="2",
            )

    def test_nsu_nao_numerico(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="15 dígitos"):
            montar_cons_nsu(
                cnpj=CNPJ,
                nsu="abc",
                ambiente="2",
            )

    def test_cufautor_e_codigo_ibge(self) -> None:
        raiz = etree.fromstring(
            montar_dist_nsu(
                cnpj=CNPJ,
                uf="GO",
                ambiente="2",
            )
        )
        assert raiz.find(f"{{{NS}}}cUFAutor").text == "52"  # type: ignore[union-attr]

    def test_sem_uf_omite_cufautor(self) -> None:
        raiz = etree.fromstring(
            montar_dist_nsu(
                cnpj=CNPJ,
                ambiente="2",
            )
        )
        assert raiz.find(f"{{{NS}}}cUFAutor") is None

    def test_cnpj_invalido(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="CNPJ"):
            montar_dist_nsu(
                cnpj="123",
                ambiente="2",
            )

    def test_ambiente_invalido(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="ambiente"):
            montar_dist_nsu(cnpj=CNPJ, ambiente="3")

    def test_cons_nsu(self) -> None:
        raiz = etree.fromstring(
            montar_cons_nsu(
                cnpj=CNPJ,
                nsu="42",
                ambiente="2",
            )
        )
        assert raiz.find(f"{{{NS}}}consNSU/{{{NS}}}NSU").text == "000000000000042"  # type: ignore[union-attr]

    def test_cons_chave(self) -> None:
        raiz = etree.fromstring(
            montar_cons_chave(
                cnpj=CNPJ,
                chave=CHAVE,
                ambiente="2",
            )
        )
        assert raiz.find(f"{{{NS}}}consChNFe/{{{NS}}}chNFe").text == CHAVE  # type: ignore[union-attr]

    def test_chave_invalida(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="44 dígitos"):
            montar_cons_chave(
                cnpj=CNPJ,
                chave="1",
                ambiente="2",
            )

    def test_pedido_nao_tem_assinatura(self) -> None:
        """O schema oficial não tem `ds:Signature`: a autenticação é o certificado no mTLS."""
        assert b"Signature" not in montar_dist_nsu(
            cnpj=CNPJ,
            ambiente="2",
        )


class TestValidacaoDoPedido:
    def test_xml_invalido_e_recusado_pelo_schema(self) -> None:
        from app.nfe.dfe import _validar

        with pytest.raises(ErroValidacaoNFe, match="recusado pelo schema"):
            _validar(b'<distDFeInt xmlns="http://www.portalfiscal.inf.br/nfe"/>')

    def test_schema_ausente_avisa(self, tmp_path, monkeypatch) -> None:
        import app.core.schemas as schemas
        from app.nfe.dfe import _validar

        monkeypatch.setattr(schemas, "raiz_schemas", lambda: tmp_path)
        with pytest.raises(ErroValidacaoNFe, match="schema ausente"):
            _validar(b"<distDFeInt/>")


class TestDocZip:
    def test_descomprime(self) -> None:
        original = b"<resNFe/>"
        assert descomprimir_doc_zip(base64.b64encode(gzip.compress(original)).decode()) == original

    def test_base64_invalido(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="base64"):
            descomprimir_doc_zip("nao-e-base64!!")

    def test_entrada_grande_demais_e_recusada(self) -> None:
        """Teto de entrada: 8 MB de base64 é o máximo que este motor aceita decodificar."""
        with pytest.raises(ErroValidacaoNFe, match="excede o limite"):
            descomprimir_doc_zip("A" * 10, max_entrada=5)

    def test_descompressao_limitada(self) -> None:
        """Bomba de descompressão: 1 MB de zeros vira muito mais; o teto corta antes da memória."""
        gigante = gzip.compress(b"\x00" * (2 * 1024 * 1024))
        conteudo = base64.b64encode(gigante).decode()
        with pytest.raises(ErroValidacaoNFe, match="acima do limite"):
            descomprimir_doc_zip(conteudo, max_bytes=1024)

    def test_gzip_truncado(self) -> None:
        """Fluxo que não termina é dado corrompido, não documento vazio."""
        completo = gzip.compress(b"<resNFe/>" * 200)
        conteudo = base64.b64encode(completo[:-12]).decode()
        with pytest.raises(ErroValidacaoNFe):
            descomprimir_doc_zip(conteudo)

    def test_gzip_invalido(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="gzip"):
            descomprimir_doc_zip(base64.b64encode(b"nao e gzip").decode())


class TestRetorno:
    def test_com_documento(self) -> None:
        resposta = interpretar_retorno(
            retorno(documentos=(("000000000000010", "resNFe_v1.01.xsd", b"<resNFe/>"),))
        )
        assert resposta.cstat == CSTAT_COM_DOCUMENTO
        assert resposta.tem_documento is True
        assert resposta.documentos[0].nsu == "000000000000010"
        assert resposta.documentos[0].schema == "resNFe_v1.01.xsd"
        assert resposta.documentos[0].xml == b"<resNFe/>"

    def test_sem_documento(self) -> None:
        resposta = interpretar_retorno(
            retorno(cstat=CSTAT_SEM_DOCUMENTO, ult_nsu="000000000000010")
        )
        assert resposta.tem_documento is False
        assert resposta.ha_mais is False

    def test_ha_mais_quando_ult_menor_que_max(self) -> None:
        resposta = interpretar_retorno(
            retorno(ult_nsu="000000000000010", max_nsu="000000000000020")
        )
        assert resposta.ha_mais is True

    def test_consumo_indevido(self) -> None:
        resposta = interpretar_retorno(retorno(cstat=CSTAT_CONSUMO_INDEVIDO))
        assert resposta.consumo_indevido is True

    def test_documento_corrompido_nao_derruba_o_lote(self) -> None:
        """Um `docZip` ruim é ignorado; o resto do lote continua aproveitável."""
        corpo = (
            f'<retDistDFeInt xmlns="{NS}" versao="1.01"><tpAmb>2</tpAmb><verAplic>AN</verAplic>'
            f"<cStat>138</cStat><xMotivo>ok</xMotivo><dhResp>2026-12-03T10:00:00-03:00</dhResp>"
            "<ultNSU>000000000000002</ultNSU><maxNSU>000000000000002</maxNSU><loteDistDFeInt>"
            '<docZip NSU="000000000000001" schema="resNFe_v1.01.xsd">nao-e-base64!!</docZip>'
            f'<docZip NSU="000000000000002" schema="resNFe_v1.01.xsd">'
            f"{base64.b64encode(gzip.compress(b'<resNFe/>')).decode()}</docZip>"
            "</loteDistDFeInt></retDistDFeInt>"
        ).encode()
        resposta = interpretar_retorno(corpo)
        assert len(resposta.documentos) == 1
        assert resposta.documentos[0].nsu == "000000000000002"

    def test_doczip_vazio_e_ignorado(self) -> None:
        corpo = (
            f'<retDistDFeInt xmlns="{NS}" versao="1.01"><tpAmb>2</tpAmb><verAplic>AN</verAplic>'
            "<cStat>138</cStat><xMotivo>ok</xMotivo><dhResp>2026-12-03T10:00:00-03:00</dhResp>"
            "<ultNSU>000000000000001</ultNSU><maxNSU>000000000000001</maxNSU><loteDistDFeInt>"
            '<docZip NSU="000000000000001" schema="resNFe_v1.01.xsd">   </docZip>'
            "</loteDistDFeInt></retDistDFeInt>"
        ).encode()
        assert interpretar_retorno(corpo).documentos == ()

    def test_aceita_envelope_soap(self) -> None:
        corpo = retorno().decode()
        envelope = (
            '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            f"{corpo}</soap:Body></soap:Envelope>"
        ).encode()
        assert interpretar_retorno(envelope).cstat == "138"

    def test_aceita_elemento(self) -> None:
        assert interpretar_retorno(etree.fromstring(retorno())).cstat == "138"

    def test_resposta_que_nao_e_df_e(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="retDistDFeInt"):
            interpretar_retorno(b'<retConsSitNFe xmlns="http://www.portalfiscal.inf.br/nfe"/>')

    def test_resposta_mal_formada(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="mal formada"):
            interpretar_retorno(b"<retDistDFeInt")

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="DOCTYPE"):
            interpretar_retorno(
                b'<!DOCTYPE x><retDistDFeInt xmlns="http://www.portalfiscal.inf.br/nfe"/>'
            )

    def test_nsu_nao_numerico_nao_quebra_ha_mais(self) -> None:
        resposta = interpretar_retorno(retorno(ult_nsu="abc", max_nsu="def"))
        assert resposta.ha_mais is False


class TestLacunas:
    def test_lacuna_entre_ult_e_max(self) -> None:
        assert lacunas(
            recebidos=("000000000000011",), ultimo_nsu="000000000000010", max_nsu="000000000000013"
        ) == ("12", "13")

    def test_sem_lacuna(self) -> None:
        assert (
            lacunas(
                recebidos=("000000000000011", "000000000000012"),
                ultimo_nsu="000000000000010",
                max_nsu="000000000000012",
            )
            == ()
        )

    def test_nsu_invalido_devolve_vazio(self) -> None:
        assert lacunas(recebidos=(), ultimo_nsu="x", max_nsu="y") == ()

    def test_recebido_nao_numerico_e_ignorado(self) -> None:
        assert lacunas(recebidos=("abc",), ultimo_nsu="0", max_nsu="2") == ("1", "2")


class TestResultado:
    def test_ha_mais_com_valor_invalido(self) -> None:
        resultado = ResultadoDistDFe(cstat="138", motivo=None, ultimo_nsu="x", max_nsu="y", nsus=())
        assert resultado.ha_mais is False


def _sem_enumerar(funcao, *, timeout_s: float = 2.0):
    """Roda `funcao` numa thread e exige que termine rápido: prova que nada percorre o intervalo inteiro.

    Enumerar 10^15 NSUs levaria anos e esgotaria a memória; o teto de tempo transforma o travamento em falha
    clara em vez de um pytest pendurado.
    """
    import threading

    resultado: dict[str, object] = {}

    def alvo() -> None:
        try:
            resultado["valor"] = funcao()
        except BaseException as exc:  # a exceção volta para a thread do teste
            resultado["erro"] = exc

    thread = threading.Thread(target=alvo, daemon=True)
    thread.start()
    thread.join(timeout_s)
    assert not thread.is_alive(), f"não terminou em {timeout_s}s: o intervalo foi enumerado"
    if "erro" in resultado:
        raise resultado["erro"]  # type: ignore[misc]
    return resultado["valor"]


NSU_ABSURDO = "999999999999999"


class TestLimiteDoLote:
    def test_limite_e_o_do_leiaute(self) -> None:
        """50 documentos por lote: NT 2014.002 v1.40 §3.5 e `maxOccurs` do `loteDistDFeInt` no XSD oficial."""
        from app.core.schemas import raiz_schemas
        from app.nfe.dfe import MAX_DOCUMENTOS_POR_LOTE

        xsd = etree.parse(str(raiz_schemas() / "nfe-distdfe-1.01" / "retDistDFeInt_v1.01.xsd"))
        xs = "http://www.w3.org/2001/XMLSchema"
        sequencia = xsd.find(
            f".//{{{xs}}}element[@name='loteDistDFeInt']//{{{xs}}}sequence[@maxOccurs]"
        )
        assert sequencia is not None
        assert int(sequencia.get("maxOccurs")) == MAX_DOCUMENTOS_POR_LOTE == 50

    def test_tamanho_da_lacuna_e_pela_conta(self) -> None:
        from app.nfe.dfe import tamanho_lacuna

        assert tamanho_lacuna(recebidos=("11",), ultimo_nsu="10", max_nsu="13") == 2
        # recebido fora do intervalo não desconta; repetido conta uma vez só
        assert tamanho_lacuna(recebidos=("5", "11", "11"), ultimo_nsu="10", max_nsu="13") == 2
        assert tamanho_lacuna(recebidos=(), ultimo_nsu="13", max_nsu="10") == 0
        assert tamanho_lacuna(recebidos=(), ultimo_nsu="x", max_nsu="10") == 0
        assert tamanho_lacuna(recebidos=("abc",), ultimo_nsu="0", max_nsu="2") == 2

    def test_tamanho_de_intervalo_de_15_digitos_nao_enumera(self) -> None:
        from app.nfe.dfe import tamanho_lacuna

        tamanho = _sem_enumerar(
            lambda: tamanho_lacuna(recebidos=("1",), ultimo_nsu="0", max_nsu=NSU_ABSURDO)
        )
        assert tamanho == int(NSU_ABSURDO) - 1

    def test_lista_de_lacunas_tem_teto_e_nao_enumera(self) -> None:
        """`maxNSU` absurdo não pode virar 10^15 strings: a lista para no teto, do menor NSU."""
        from app.nfe.dfe import MAX_DOCUMENTOS_POR_LOTE

        faltando = _sem_enumerar(
            lambda: lacunas(recebidos=("2",), ultimo_nsu="0", max_nsu=NSU_ABSURDO)
        )
        assert len(faltando) == MAX_DOCUMENTOS_POR_LOTE
        assert faltando[:3] == ("1", "3", "4")

    def test_teto_explicito(self) -> None:
        assert lacunas(recebidos=(), ultimo_nsu="0", max_nsu="10", limite=3) == ("1", "2", "3")


class TestLacunasDoLote:
    """O lote cobre `(NSU pedido, ultNSU]`; o que falta nele é lacuna, e mais que um lote cabe é resposta inconsistente."""

    def test_ultnsu_absurdo_e_recusado_sem_enumerar(self) -> None:
        from app.nfe.dfe import LoteDFeInconsistente, lacunas_do_lote

        with pytest.raises(LoteDFeInconsistente, match="excede o limite de 50"):
            _sem_enumerar(
                lambda: lacunas_do_lote(
                    recebidos=("000000000000001",),
                    nsu_pedido="000000000000000",
                    ultimo_nsu=NSU_ABSURDO,
                )
            )

    def test_ultnsu_absurdo_sem_documento_tambem_e_recusado(self) -> None:
        from app.nfe.dfe import LoteDFeInconsistente, lacunas_do_lote

        with pytest.raises(LoteDFeInconsistente):
            _sem_enumerar(
                lambda: lacunas_do_lote(recebidos=(), nsu_pedido="0", ultimo_nsu=NSU_ABSURDO)
            )

    def test_cinquenta_faltantes_cabem_no_lote(self) -> None:
        from app.nfe.dfe import lacunas_do_lote

        faltando = lacunas_do_lote(recebidos=(), nsu_pedido="0", ultimo_nsu="50")
        assert faltando == tuple(str(n) for n in range(1, 51))

    def test_cinquenta_e_um_faltantes_nao_cabem(self) -> None:
        from app.nfe.dfe import LoteDFeInconsistente, lacunas_do_lote

        with pytest.raises(LoteDFeInconsistente) as exc:
            lacunas_do_lote(recebidos=(), nsu_pedido="0", ultimo_nsu="51")
        assert exc.value.tamanho == 51
        assert exc.value.limite == 50

    def test_documento_faltando_no_meio_e_lacuna(self) -> None:
        """`docZip` corrompido é descartado na leitura: o NSU dele tem de aparecer para o `consNSU`."""
        from app.nfe.dfe import lacunas_do_lote

        assert lacunas_do_lote(recebidos=("1", "2", "4", "5"), nsu_pedido="0", ultimo_nsu="5") == (
            "3",
        )

    def test_pedido_anterior_ao_primeiro_nsu_disponivel_nao_e_lacuna(self) -> None:
        """NT 2014.002 §3.5: NSU pedido anterior ao primeiro disponível começa no mais antigo (< 90 dias).

        O trecho antes do primeiro documento entregue não é recuperável por `consNSU`; contá-lo recusaria a
        primeira sincronização de qualquer emitente com mais de 90 dias de histórico.
        """
        from app.nfe.dfe import lacunas_do_lote

        assert lacunas_do_lote(
            recebidos=("70001", "70002", "70004"), nsu_pedido="0", ultimo_nsu="70004"
        ) == ("70003",)

    def test_resposta_atrasada_nao_tem_lacuna(self) -> None:
        from app.nfe.dfe import lacunas_do_lote

        assert lacunas_do_lote(recebidos=(), nsu_pedido="10", ultimo_nsu="4") == ()

    def test_nsu_nao_numerico_vira_vazio(self) -> None:
        from app.nfe.dfe import lacunas_do_lote

        assert lacunas_do_lote(recebidos=("abc",), nsu_pedido="x", ultimo_nsu="y") == ()
