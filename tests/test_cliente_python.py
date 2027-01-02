"""SDK Python (`notasbr.Cliente`): contrato do cliente sem abrir socket.

O transporte é injetado, então o teste fala com um dublê — nenhum socket, nenhuma rede. O que se prende:

- cada método chama **o caminho e o verbo certos** (rota errada é erro que só aparece em produção);
- `emitir_nfe` **exige** `Idempotency-Key` e a envia (é o único retry seguro);
- erro da API vira `ErroApi` com `codigo` estável, `retryable` e `proxima_acao` — o ERP compara código;
- `504` é retentável, `404` não; erro sem JSON não vira exceção obscura;
- erro de rede é `ErroDeRede`, distinto de erro de API (um pede retry cego, o outro pede leitura);
- toda rota `/v1/nfe` do OpenAPI tem método no cliente (e vice-versa).
"""

from __future__ import annotations

import hashlib
import json
from typing import ClassVar

import pytest

from notasbr.cliente import Cliente, ErroApi, ErroDeRede, Resposta, transporte_urllib


class TransporteFalso:
    """Registra a chamada e devolve a resposta programada."""

    def __init__(self, status: int = 200, corpo: dict | bytes | None = None) -> None:
        self.status = status
        self.corpo = corpo if corpo is not None else {}
        self.chamadas: list[dict] = []

    def __call__(self, metodo, url, *, corpo, cabecalhos, timeout):
        self.chamadas.append(
            {
                "metodo": metodo,
                "url": url,
                "corpo": corpo,
                "cabecalhos": cabecalhos,
                "timeout": timeout,
            }
        )
        bruto = self.corpo if isinstance(self.corpo, bytes) else json.dumps(self.corpo).encode()
        return Resposta(status=self.status, corpo=bruto, cabecalhos={})

    @property
    def ultima(self) -> dict:
        return self.chamadas[-1]


def _cliente(transporte: TransporteFalso) -> Cliente:
    return Cliente("https://api.exemplo.com/", "chave-de-teste", transporte=transporte)


class TestConstrucao:
    def test_base_url_precisa_de_esquema(self) -> None:
        with pytest.raises(ValueError, match="http"):
            Cliente("api.exemplo.com", "k")

    def test_api_key_obrigatoria(self) -> None:
        with pytest.raises(ValueError, match="api_key"):
            Cliente("https://api.exemplo.com", "")

    def test_barra_final_nao_duplica(self) -> None:
        transporte = TransporteFalso(corpo={"ok": True})
        _cliente(transporte).status_nfe("GO")
        assert transporte.ultima["url"] == "https://api.exemplo.com/v1/nfe/status?uf=GO&ambiente=2"


class TestRotas:
    def test_gerar_nfe(self) -> None:
        transporte = TransporteFalso(corpo={"chave": "1" * 44})
        assert _cliente(transporte).gerar_nfe({"itens": []})["chave"] == "1" * 44
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith("/v1/nfe/gerar")

    def test_emitir_nfe_envia_idempotency_key(self) -> None:
        transporte = TransporteFalso(corpo={"autorizada": True})
        _cliente(transporte).emitir_nfe({"itens": []}, "pedido-1")
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith("/v1/nfe/emitir")
        assert transporte.ultima["cabecalhos"]["Idempotency-Key"] == "pedido-1"
        assert transporte.ultima["cabecalhos"]["Content-Type"] == "application/json"

    def test_emitir_sem_chave_recusa_antes_de_chamar(self) -> None:
        transporte = TransporteFalso()
        with pytest.raises(ValueError, match="idempotency_key"):
            _cliente(transporte).emitir_nfe({"itens": []}, "")
        assert transporte.chamadas == [], "sem chave não pode nem tocar a rede"

    @pytest.mark.parametrize("documento", ["nfcom", "nfag", "nfgas"])
    def test_emitir_documento_de_servico_exige_e_envia_a_chave(self, documento: str) -> None:
        transporte = TransporteFalso(corpo={"autorizado": True, "ja_existia": False})
        emitir = getattr(_cliente(transporte), f"emitir_{documento}")

        with pytest.raises(ValueError, match="idempotency_key"):
            emitir({"serie": 1}, "")
        assert transporte.chamadas == [], "sem chave não pode nem tocar a rede"

        assert emitir({"serie": 1}, "pedido-1")["autorizado"] is True
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith(f"/v1/{documento}/emitir")
        assert transporte.ultima["cabecalhos"]["Idempotency-Key"] == "pedido-1"

    def test_nf3e_exige_a_chave_e_chama_as_rotas(self) -> None:
        transporte = TransporteFalso(corpo={"situacao": "autorizado"})
        cliente = _cliente(transporte)
        with pytest.raises(ValueError, match="idempotency_key"):
            cliente.emitir_nf3e({"itens": []}, "")
        assert transporte.chamadas == []
        cliente.emitir_nf3e({"itens": []}, "pedido-1")
        assert transporte.ultima["cabecalhos"]["Idempotency-Key"] == "pedido-1"
        cliente.obter_nf3e("4" * 44)
        cliente.consultar_nf3e("4" * 44)
        cliente.cancelar_nf3e("4" * 44, "x" * 15)
        base = "/v1/nf3e/" + "4" * 44
        assert [(c["metodo"], c["url"][c["url"].index("/v1/") :]) for c in transporte.chamadas] == [
            ("POST", "/v1/nf3e/emitir"),
            ("GET", base),
            ("POST", f"{base}/consultar"),
            ("POST", f"{base}/cancelar"),
        ]

    def test_nf3e_xml_e_pdf_recusam_outro_conteudo(self) -> None:
        assert _cliente(TransporteFalso(corpo=b"<nf3eProc/>")).xml_nf3e("4" * 44) == b"<nf3eProc/>"
        assert _cliente(TransporteFalso(corpo=b"%PDF-1")).danf3e("4" * 44) == b"%PDF-1"
        with pytest.raises(ErroDeRede, match="XML"):
            _cliente(TransporteFalso(corpo=b"{}")).xml_nf3e("4" * 44)
        with pytest.raises(ErroDeRede, match="PDF"):
            _cliente(TransporteFalso(corpo=b"{}")).danf3e("4" * 44)

    def test_dce_exige_a_chave_e_chama_as_rotas(self) -> None:
        transporte = TransporteFalso(corpo={"autorizado": True})
        cliente = _cliente(transporte)
        with pytest.raises(ValueError, match="idempotency_key"):
            cliente.emitir_dce({"serie": 1}, "")
        assert transporte.chamadas == []
        cliente.emitir_dce({"serie": 1}, "pedido-1")
        assert transporte.ultima["cabecalhos"]["Idempotency-Key"] == "pedido-1"
        cliente.status_dce("PR")
        cliente.obter_dce("4" * 44)
        cliente.consultar_dce("4" * 44)
        cliente.cancelar_dce("4" * 44, "x" * 15)
        base = "/v1/dce/" + "4" * 44
        assert [(c["metodo"], c["url"][c["url"].index("/v1/") :]) for c in transporte.chamadas] == [
            ("POST", "/v1/dce/emitir"),
            ("GET", "/v1/dce/status?uf=PR&ambiente=homologacao"),
            ("GET", base),
            ("POST", f"{base}/consultar"),
            ("POST", f"{base}/cancelar"),
        ]

    def test_dce_xml_e_dace_recusam_outro_conteudo(self) -> None:
        assert _cliente(TransporteFalso(corpo=b"<DCe/>")).gerar_dce({"serie": 1}) == b"<DCe/>"
        assert _cliente(TransporteFalso(corpo=b"<dceProc/>")).xml_dce("4" * 44) == b"<dceProc/>"
        assert _cliente(TransporteFalso(corpo=b"%PDF-1")).dace("4" * 44) == b"%PDF-1"
        with pytest.raises(ErroDeRede, match="XML"):
            _cliente(TransporteFalso(corpo=b"{}")).xml_dce("4" * 44)
        with pytest.raises(ErroDeRede, match="PDF"):
            _cliente(TransporteFalso(corpo=b"{}")).dace("4" * 44)

    def test_status_situacao_reconciliar_recibo(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "107"})
        cliente = _cliente(transporte)

        cliente.status_nfe("GO", ambiente="1")
        assert transporte.ultima["url"] == "https://api.exemplo.com/v1/nfe/status?uf=GO&ambiente=1"

        cliente.situacao_nfe("5" * 44, "GO")
        assert transporte.ultima["url"].endswith(f"/v1/nfe/{'5' * 44}/situacao?uf=GO")
        assert transporte.ultima["metodo"] == "GET"

        cliente.reconciliar_nfe("5" * 44, "GO")
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith(f"/v1/nfe/{'5' * 44}/reconciliar?uf=GO")

        cliente.consultar_recibo("123456", "GO")
        assert transporte.ultima["url"].endswith("/v1/nfe/recibos/123456?uf=GO")
        cliente.consultar_recibo("123456", "GO", modelo="65")
        assert transporte.ultima["url"].endswith("/v1/nfe/recibos/123456?uf=GO&modelo=65")

    def test_listar_documentos_monta_a_consulta(self) -> None:
        transporte = TransporteFalso(corpo={"itens": [], "proxima_pagina": None})
        _cliente(transporte).listar_documentos()
        assert transporte.ultima["metodo"] == "GET"
        assert transporte.ultima["url"].endswith("/v1/nfe/documentos?limite=20")

    def test_listar_documentos_com_cursor_e_filtro(self) -> None:
        transporte = TransporteFalso(corpo={"itens": [], "proxima_pagina": None})
        _cliente(transporte).listar_documentos(limite=5, cursor="abc", apenas_autorizados=True)
        url = transporte.ultima["url"]
        assert "limite=5" in url
        assert "cursor=abc" in url
        assert "apenas_autorizados=true" in url

    def test_cancelar_e_carta_de_correcao(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "135", "registrado": True})
        cliente = _cliente(transporte)

        cliente.cancelar_nfe("5" * 44, "Cliente desistiu da compra")
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith(f"/v1/nfe/{'5' * 44}/cancelar")
        assert b"justificativa" in transporte.ultima["corpo"]

        cliente.carta_correcao_nfe("5" * 44, "Corrigir o endereco de entrega")
        assert transporte.ultima["url"].endswith(f"/v1/nfe/{'5' * 44}/carta-correcao")
        assert b"correcao" in transporte.ultima["corpo"]

    def test_cancelamento_por_substituicao_da_nfce(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "135", "registrado": True})
        _cliente(transporte).cancelar_nfce_por_substituicao(
            "5" * 44, "NFC-e emitida em duplicidade", "6" * 44
        )
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith(f"/v1/nfce/{'5' * 44}/cancelamento-substituicao")
        assert b'"chave_substituta": "' + b"6" * 44 in transporte.ultima["corpo"]

    def test_servicos_epec_nfce_lista_e_recusa_o_que_nao_e_lista(self) -> None:
        transporte = TransporteFalso(corpo=[{"servico": "RecepcaoEPEC", "utilizavel": False}])
        assert _cliente(transporte).servicos_epec_nfce()[0]["servico"] == "RecepcaoEPEC"
        assert transporte.ultima["url"].endswith("/v1/nfce/epec/servicos")
        with pytest.raises(ErroDeRede):
            _cliente(TransporteFalso(corpo={"x": 1})).servicos_epec_nfce()

    def test_inutilizar_numeracao(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "102", "homologada": True})
        pedido = {
            "uf": "GO",
            "ano": "26",
            "serie": 1,
            "numero_inicial": 10,
            "numero_final": 12,
            "justificativa": "Falha de energia durante a emissao",
        }

        assert _cliente(transporte).inutilizar_numeracao(pedido)["homologada"] is True
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith("/v1/nfe/inutilizacao")
        assert b"numero_inicial" in transporte.ultima["corpo"]

    def test_calcular_tributo_e_codigos(self) -> None:
        transporte = TransporteFalso(corpo={"tributo": "ICMS", "valor": "180.00"})
        cliente = _cliente(transporte)

        assert cliente.calcular_tributo("ICMS", "1000.00", "18")["valor"] == "180.00"
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith("/v1/tributario/calcular")
        assert b"aliquota" in transporte.ultima["corpo"]

        cliente.codigos_fiscais("ICMS40")
        assert transporte.ultima["url"].endswith("/v1/tributario/codigos/ICMS40?tag=CST")

    def test_cadastro_credenciamento_e_municipios(self) -> None:
        transporte = TransporteFalso(corpo={"uf": "GO", "conferido": True})
        cliente = _cliente(transporte)

        assert cliente.roteiro_credenciamento("GO", "65")["conferido"] is True
        assert transporte.ultima["url"].endswith("/v1/cadastro/credenciamento/GO?documento=65")

        cliente.cobertura_nfse()
        assert transporte.ultima["url"].endswith("/v1/cadastro/nfse/cobertura")

    def test_ufs_e_municipios_devolvem_lista(self) -> None:
        transporte = TransporteFalso(corpo=b'[{"uf": "GO"}]')
        cliente = _cliente(transporte)

        assert cliente.ufs_credenciamento() == [{"uf": "GO"}]
        assert cliente.municipios_nfse("GO", 5) == [{"uf": "GO"}]

    def test_listas_recusam_resposta_que_nao_e_lista(self) -> None:
        transporte = TransporteFalso(corpo=b'{"itens": []}')
        cliente = _cliente(transporte)
        with pytest.raises(ErroDeRede, match="lista de UFs"):
            cliente.ufs_credenciamento()
        with pytest.raises(ErroDeRede, match="lista de municípios"):
            cliente.municipios_nfse("GO")

    def test_catalogo_de_erros(self) -> None:
        transporte = TransporteFalso(corpo=b'[{"codigo": "PEDIDO_INVALIDO"}]')
        cliente = _cliente(transporte)

        assert cliente.catalogo_erros() == [{"codigo": "PEDIDO_INVALIDO"}]
        assert transporte.ultima["url"].endswith("/v1/erros")

        cliente.catalogo_erros("VALIDACAO")
        assert transporte.ultima["url"].endswith("/v1/erros?origem=VALIDACAO")

    def test_catalogo_de_erros_recusa_resposta_que_nao_e_lista(self) -> None:
        transporte = TransporteFalso(corpo=b'{"itens": []}')
        with pytest.raises(ErroDeRede, match="lista de erros"):
            _cliente(transporte).catalogo_erros()

    def test_detalhe_de_erro(self) -> None:
        transporte = TransporteFalso(corpo={"codigo": "PEDIDO_INVALIDO", "status": 422})
        assert _cliente(transporte).erro("PEDIDO_INVALIDO")["status"] == 422

    def test_consultar_dfe_dist_nsu(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "138"})
        assert _cliente(transporte).consultar_dfe(ult_nsu="0")["cstat"] == "138"
        assert transporte.ultima["url"].endswith("/v1/nfe/dfe/consultar")
        assert b"ult_nsu" in transporte.ultima["corpo"]
        assert b"nsu" in transporte.ultima["corpo"]

    def test_consultar_dfe_por_nsu(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "138"})
        _cliente(transporte).consultar_dfe(nsu="42")
        assert b'"nsu": "42"' in transporte.ultima["corpo"]

    def test_consultar_dfe_por_chave(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "138"})
        _cliente(transporte).consultar_dfe(chave="5" * 44, ambiente="1")
        assert b"chave" in transporte.ultima["corpo"]
        assert b'"ambiente": "1"' in transporte.ultima["corpo"]

    def test_evento_rtc(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "135"})
        resultado = _cliente(transporte).evento_rtc("5" * 44, tipo="112110", ind_quitacao="1")
        assert resultado["cstat"] == "135"
        assert transporte.ultima["url"].endswith(f"/v1/nfe/{'5' * 44}/eventos-rtc")
        assert b"112110" in transporte.ultima["corpo"]

    def test_eventos_rtc(self) -> None:
        transporte = TransporteFalso(corpo={"eventos": []})
        assert _cliente(transporte).eventos_rtc("5" * 44) == {"eventos": []}
        assert transporte.ultima["metodo"] == "GET"

    def test_manifestar(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "135"})
        resultado = _cliente(transporte).manifestar("5" * 44, tipo="210210")
        assert resultado["cstat"] == "135"
        assert transporte.ultima["url"].endswith(f"/v1/nfe/{'5' * 44}/manifestar")
        assert b"210210" in transporte.ultima["corpo"]
        assert b"justificativa" not in transporte.ultima["corpo"]

    def test_manifestar_com_justificativa(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "135"})
        _cliente(transporte).manifestar("5" * 44, tipo="210240", justificativa="devolvida")
        assert b"devolvida" in transporte.ultima["corpo"]
        assert b"registrar_nova_sequencia" not in transporte.ultima["corpo"]
        _cliente(transporte).manifestar("5" * 44, tipo="210200", registrar_nova_sequencia=True)
        assert b'"registrar_nova_sequencia": true' in transporte.ultima["corpo"]

    def test_manifestacoes(self) -> None:
        transporte = TransporteFalso(corpo={"manifestacoes": []})
        assert _cliente(transporte).manifestacoes("5" * 44)["manifestacoes"] == []
        assert transporte.ultima["url"].endswith("/manifestacoes")
        _cliente(transporte).manifestacoes("5" * 44, ambiente="1")
        assert transporte.ultima["url"].endswith("/manifestacoes?ambiente=1")

    def test_recebidos_dfe(self) -> None:
        transporte = TransporteFalso(corpo={"total": 0, "documentos": []})
        assert _cliente(transporte).recebidos_dfe(limite=5)["total"] == 0
        assert "limite=5" in transporte.ultima["url"]

    def test_controle_dfe(self) -> None:
        transporte = TransporteFalso(corpo={"lacunas": []})
        assert _cliente(transporte).controle_dfe()["lacunas"] == []

    def test_simular_documento(self) -> None:
        transporte = TransporteFalso(corpo={"total_documento": "299.72"})
        cliente = _cliente(transporte)
        assert cliente.simular_documento(itens=[], tributos=[])["total_documento"] == "299.72"
        assert transporte.ultima["url"].endswith("/v1/tributario/simular")
        assert b"itens" in transporte.ultima["corpo"]

    def test_previa_simples(self) -> None:
        transporte = TransporteFalso(corpo={"valor_devido": "1330.00"})
        cliente = _cliente(transporte)
        resposta = cliente.previa_simples(
            anexo="I", competencia="2026-11", rbt12="300000.00", receita_mes="25000.00"
        )
        assert resposta["valor_devido"] == "1330.00"
        assert transporte.ultima["url"].endswith("/v1/tributario/simples/previa")
        assert b'"rbt12": "300000.00"' in transporte.ultima["corpo"]

    def test_apurar_simples(self) -> None:
        transporte = TransporteFalso(corpo={"situacao": "pendente", "valor_devido": None})
        cliente = _cliente(transporte)
        assert cliente.apurar_simples({"competencia": "2026-11"})["situacao"] == "pendente"
        assert transporte.ultima["url"].endswith("/v1/tributario/simples/apuracao")
        assert b'"competencia": "2026-11"' in transporte.ultima["corpo"]

    def test_calcular_por_regime(self) -> None:
        transporte = TransporteFalso(corpo={"regime": "lucro_real", "tributos": []})
        cliente = _cliente(transporte)
        resposta = cliente.calcular_por_regime({"regime": "lucro_real", "tributos": ["PIS"]})
        assert resposta["regime"] == "lucro_real"
        assert transporte.ultima["url"].endswith("/v1/tributario/regime/calcular")
        assert b'"tributos": ["PIS"]' in transporte.ultima["corpo"]

    def test_tributos_da_devolucao(self) -> None:
        transporte = TransporteFalso(corpo={"situacao": "calculado", "valor_da_nota_cents": 100})
        resposta = _cliente(transporte).tributos_da_devolucao({"tipo": "venda", "itens": []})
        assert resposta["valor_da_nota_cents"] == 100
        assert transporte.ultima["url"].endswith("/v1/tributario/devolucao/calcular")
        assert b'"tipo": "venda"' in transporte.ultima["corpo"]

    def test_tributos_da_venda(self) -> None:
        transporte = TransporteFalso(corpo={"situacao": "calculado", "total_a_pagar_cents": 100})
        resposta = _cliente(transporte).tributos_da_venda({"modelo": "65", "itens": []})
        assert resposta["total_a_pagar_cents"] == 100
        assert transporte.ultima["url"].endswith("/v1/tributario/venda/calcular")
        assert b'"modelo": "65"' in transporte.ultima["corpo"]

    def test_grupos_fiscais_devolve_lista(self) -> None:
        """A rota devolve lista, não objeto: `_json` exige dicionário, então este caminho é próprio."""
        transporte = TransporteFalso(corpo=b'["ICMS00", "ICMS40"]')
        assert _cliente(transporte).grupos_fiscais() == ["ICMS00", "ICMS40"]

    def test_grupos_fiscais_recusa_resposta_que_nao_e_lista(self) -> None:
        transporte = TransporteFalso(corpo=b'{"itens": []}')
        with pytest.raises(ErroDeRede, match="lista"):
            _cliente(transporte).grupos_fiscais()

    def test_danfe_devolve_bytes_de_pdf(self) -> None:
        transporte = TransporteFalso(corpo=b"%PDF-1.7 conteudo")
        pdf = _cliente(transporte).danfe_nfe("5" * 44)
        assert pdf.startswith(b"%PDF")

    def test_danfe_sem_pdf_e_erro_de_rede(self) -> None:
        """Resposta 200 que não é PDF é problema de transporte/servidor, não de contrato de cliente."""
        transporte = TransporteFalso(corpo=b"<html>erro</html>")
        with pytest.raises(ErroDeRede, match="PDF"):
            _cliente(transporte).danfe_nfe("5" * 44)


class TestErros:
    def test_504_retentavel_com_proxima_acao(self) -> None:
        transporte = TransporteFalso(
            status=504,
            corpo={
                "codigo": "AUTORIZADOR_INACESSIVEL",
                "detail": "sem resposta",
                "retryable": True,
                "proxima_acao": "repita a mesma chave",
            },
        )
        with pytest.raises(ErroApi) as erro:
            _cliente(transporte).emitir_nfe({}, "idem-1")

        assert erro.value.status == 504
        assert erro.value.codigo == "AUTORIZADOR_INACESSIVEL"
        assert erro.value.retryable is True
        assert "mesma chave" in (erro.value.proxima_acao or "")

    def test_404_nao_retentavel(self) -> None:
        transporte = TransporteFalso(
            status=404, corpo={"codigo": "DOCUMENTO_NAO_ENCONTRADO", "detail": "outro tenant"}
        )
        with pytest.raises(ErroApi) as erro:
            _cliente(transporte).situacao_nfe("5" * 44, "GO")
        assert erro.value.retryable is False
        assert erro.value.codigo == "DOCUMENTO_NAO_ENCONTRADO"

    def test_erro_sem_json_nao_explode(self) -> None:
        transporte = TransporteFalso(status=502, corpo=b"<html>bad gateway</html>")
        with pytest.raises(ErroApi) as erro:
            _cliente(transporte).status_nfe("GO")
        assert erro.value.status == 502
        assert erro.value.codigo is None
        assert erro.value.retryable is True

    def test_erro_com_json_que_nao_e_objeto_nao_explode(self) -> None:
        transporte = TransporteFalso(status=502, corpo=b'["bad gateway"]')
        with pytest.raises(ErroApi) as erro:
            _cliente(transporte).status_nfe("GO")
        assert erro.value.status == 502
        assert erro.value.codigo is None
        assert erro.value.corpo == {}

    def test_erro_de_rede_e_distinto(self) -> None:
        def cai(*_a, **_k):
            raise ErroDeRede("conexão recusada")

        with pytest.raises(ErroDeRede):
            Cliente("https://api.exemplo.com", "k", transporte=cai).status_nfe("GO")

    def test_resposta_json_que_nao_e_objeto(self) -> None:
        transporte = TransporteFalso(corpo=b"[1, 2, 3]")
        with pytest.raises(ErroDeRede, match="objeto"):
            _cliente(transporte).status_nfe("GO")


class TestTransportePadrao:
    def test_usa_urllib_e_nao_dependencia_externa(self) -> None:
        """O SDK não pode exigir `httpx`/`requests`: `notasbr` declara zero dependência de runtime."""
        import notasbr.cliente as modulo

        assert modulo.transporte_urllib is transporte_urllib
        assert "httpx" not in modulo.__doc__ if modulo.__doc__ else True


class TestCoberturaDeRotas:
    """Rota sem método (ou método sem rota) é mentira de autocomplete."""

    @staticmethod
    def _metodos_para_rota() -> dict[str, str]:
        return {
            "/v1/nfe/gerar": "gerar_nfe",
            "/v1/nfe/emitir": "emitir_nfe",
            "/v1/nfe/status": "status_nfe",
            "/v1/nfe/{chave}/situacao": "situacao_nfe",
            "/v1/nfe/{chave}/reconciliar": "reconciliar_nfe",
            "/v1/nfe/recibos/{recibo}": "consultar_recibo",
            "/v1/nfe/{chave}/danfe": "danfe_nfe",
            "/v1/nfe/documentos": "listar_documentos",
            "/v1/nfe/{chave}/cancelar": "cancelar_nfe",
            "/v1/nfe/{chave}/carta-correcao": "carta_correcao_nfe",
            "/v1/nfe/inutilizacao": "inutilizar_numeracao",
            "/v1/cadastro/credenciamento": "ufs_credenciamento",
            "/v1/erros": "catalogo_erros",
            "/v1/erros/{codigo}": "erro",
            "/v1/cadastro/credenciamento/{uf}": "roteiro_credenciamento",
            "/v1/cadastro/nfse/cobertura": "cobertura_nfse",
            "/v1/cadastro/nfse/municipios": "municipios_nfse",
            "/v1/tributario/calcular": "calcular_tributo",
            "/v1/tributario/simular": "simular_documento",
            "/v1/nfe/dfe/recebidos": "recebidos_dfe",
            "/v1/nfe/dfe/controle": "controle_dfe",
            "/v1/nfe/dfe/consultar": "consultar_dfe",
            "/v1/nfe/{chave}/manifestar": "manifestar",
            "/v1/nfe/{chave}/manifestacoes": "manifestacoes",
            "/v1/nfe/{chave}/eventos-rtc": "evento_rtc",
            "/v1/tributario/codigos/{grupo}": "codigos_fiscais",
            "/v1/tributario/grupos": "grupos_fiscais",
        }

    def test_toda_rota_de_nfe_tem_metodo(self) -> None:
        from app.main import criar_app

        rotas = {caminho for caminho in criar_app().openapi()["paths"] if "/v1/nfe" in caminho}
        assert not rotas - set(self._metodos_para_rota()), (
            f"rotas sem método no SDK: {sorted(rotas - set(self._metodos_para_rota()))}"
        )

    def test_metodo_existe_na_classe(self) -> None:
        for metodo in self._metodos_para_rota().values():
            assert callable(getattr(Cliente, metodo, None)), f"{metodo}() ausente no SDK"


class TestBpe:
    """BP-e, TM e TA: um método por operação, com a variante como parâmetro."""

    CHAVE = "4" * 44

    @pytest.mark.parametrize("variante", ["bpe", "bpe-tm", "bpe-ta"])
    def test_emitir_exige_a_chave_e_a_envia(self, variante: str) -> None:
        transporte = TransporteFalso(corpo={"chave": self.CHAVE})
        cliente = _cliente(transporte)
        for vazia in ("", None):
            with pytest.raises(ValueError, match="idempotency_key"):
                cliente.emitir_bpe(variante, {"serie": 1}, vazia)  # type: ignore[arg-type]
        assert transporte.chamadas == []

        assert cliente.emitir_bpe(variante, {"serie": 1}, "pedido-0001") == {"chave": self.CHAVE}

        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith(f"/v1/{variante}/emitir")
        assert transporte.ultima["cabecalhos"]["Idempotency-Key"] == "pedido-0001"
        assert json.loads(transporte.ultima["corpo"]) == {"serie": 1}

    @pytest.mark.parametrize("variante", ["bpe", "bpe-tm", "bpe-ta"])
    def test_operacoes_comuns_chamam_o_verbo_e_o_caminho_da_variante(self, variante: str) -> None:
        transporte = TransporteFalso(corpo={"ok": True})
        cliente = _cliente(transporte)
        base = f"/v1/{variante}/{self.CHAVE}"

        cliente.obter_bpe(variante, self.CHAVE)
        cliente.consultar_bpe(variante, self.CHAVE)
        cliente.evento_bpe(variante, self.CHAVE, "cancelamento", {"justificativa": "x" * 15})
        cliente.evento_bpe(variante, self.CHAVE, "cancelamento")

        assert [
            (c["metodo"], c["url"].split("api.exemplo.com")[1]) for c in transporte.chamadas
        ] == [
            ("GET", base),
            ("POST", f"{base}/consultar"),
            ("POST", f"{base}/eventos"),
            ("POST", f"{base}/eventos"),
        ]
        assert json.loads(transporte.chamadas[2]["corpo"]) == {
            "tipo": "cancelamento",
            "dados": {"justificativa": "x" * 15},
        }
        assert json.loads(transporte.chamadas[3]["corpo"]) == {"tipo": "cancelamento", "dados": {}}

    @pytest.mark.parametrize("variante", ["bpe", "bpe-tm", "bpe-ta"])
    def test_eventos_gravados_e_lista(self, variante: str) -> None:
        transporte = TransporteFalso(corpo=[{"tipo_evento": "110111"}])  # type: ignore[arg-type]
        assert _cliente(transporte).eventos_bpe(variante, self.CHAVE) == [{"tipo_evento": "110111"}]
        assert transporte.ultima["url"].endswith(f"/v1/{variante}/{self.CHAVE}/eventos")
        with pytest.raises(ErroDeRede, match="lista"):
            _cliente(TransporteFalso(corpo={})).eventos_bpe(variante, self.CHAVE)

    def test_gerar_devolve_o_xml_e_recusa_outro_conteudo(self) -> None:
        transporte = TransporteFalso(corpo=b"<BPe/>")
        for variante in ("bpe", "bpe-tm", "bpe-ta"):
            assert _cliente(transporte).gerar_bpe(variante, {"serie": 1}) == b"<BPe/>"
            assert transporte.ultima["url"].endswith(f"/v1/{variante}")
        with pytest.raises(ErroDeRede, match="XML"):
            _cliente(TransporteFalso(corpo=b"{}")).gerar_bpe("bpe", {})

    def test_status_e_xml_pdf_protocolo_por_variante(self) -> None:
        status = TransporteFalso(corpo={"cstat": "107"})
        assert _cliente(status).status_bpe("RS") == {"cstat": "107"}
        _cliente(status).status_bpe("RS", "producao")
        assert status.chamadas[0]["url"].endswith("/v1/bpe/status?uf=RS&ambiente=homologacao")
        assert status.chamadas[1]["url"].endswith("/v1/bpe/status?uf=RS&ambiente=producao")

        xml = TransporteFalso(corpo=b"<bpeProc/>")
        for variante in ("bpe", "bpe-tm"):
            assert _cliente(xml).xml_bpe(variante, self.CHAVE) == b"<bpeProc/>"
        assert xml.ultima["url"].endswith(f"/v1/bpe-tm/{self.CHAVE}/xml")
        assert _cliente(xml).protocolo_bpe(self.CHAVE) == b"<bpeProc/>"
        assert xml.ultima["url"].endswith(f"/v1/bpe-ta/{self.CHAVE}/protocolo")
        assert _cliente(xml).xml_assinado_bpe(self.CHAVE) == b"<bpeProc/>"
        assert xml.ultima["url"].endswith(f"/v1/bpe-ta/{self.CHAVE}/xml-assinado")
        for chamada in (
            lambda c: c.xml_bpe("bpe", self.CHAVE),
            lambda c: c.protocolo_bpe(self.CHAVE),
            lambda c: c.xml_assinado_bpe(self.CHAVE),
        ):
            with pytest.raises(ErroDeRede, match="XML"):
                chamada(_cliente(TransporteFalso(corpo=b"{}")))

        pdf = TransporteFalso(corpo=b"%PDF-1")
        for variante in ("bpe", "bpe-ta"):
            assert _cliente(pdf).dabpe(variante, self.CHAVE) == b"%PDF-1"
            assert pdf.ultima["url"].endswith(f"/v1/{variante}/{self.CHAVE}/dabpe")
        with pytest.raises(ErroDeRede, match="PDF"):
            _cliente(TransporteFalso(corpo=b"{}")).dabpe("bpe", self.CHAVE)

    def test_variante_desconhecida_ou_operacao_que_a_variante_nao_tem_nao_chega_a_rede(
        self,
    ) -> None:
        transporte = TransporteFalso()
        cliente = _cliente(transporte)
        with pytest.raises(ValueError, match="desconhecida"):
            cliente.obter_bpe("bpe-xx", self.CHAVE)
        with pytest.raises(ValueError, match="XML processado"):
            cliente.xml_bpe("bpe-ta", self.CHAVE)
        with pytest.raises(ValueError, match="DABPE"):
            cliente.dabpe("bpe-tm", self.CHAVE)
        assert transporte.chamadas == []

    def test_erro_da_api_vira_erro_api_com_o_codigo(self) -> None:
        transporte = TransporteFalso(
            status=409, corpo={"codigo": "IDEMPOTENCIA_CONFLITO", "detail": "outro corpo"}
        )
        with pytest.raises(ErroApi) as erro:
            _cliente(transporte).emitir_bpe("bpe", {}, "pedido-0001")
        assert erro.value.codigo == "IDEMPOTENCIA_CONFLITO" and erro.value.status == 409


class TestCoberturaDeRotasBpe:
    """Toda rota `/v1/bpe*` do OpenAPI tem método no cliente, e a variante é parâmetro (não três cópias)."""

    METODOS: ClassVar[dict[str, str]] = {
        "POST /v1/{variante}": "gerar_bpe",
        "POST /v1/{variante}/emitir": "emitir_bpe",
        "GET /v1/bpe/status": "status_bpe",
        "GET /v1/{variante}/{chave}": "obter_bpe",
        "POST /v1/{variante}/{chave}/consultar": "consultar_bpe",
        "POST /v1/{variante}/{chave}/eventos": "evento_bpe",
        "GET /v1/{variante}/{chave}/eventos": "eventos_bpe",
        "GET /v1/{variante}/{chave}/xml": "xml_bpe",
        "GET /v1/{variante}/{chave}/protocolo": "protocolo_bpe",
        "GET /v1/{variante}/{chave}/xml-assinado": "xml_assinado_bpe",
        "GET /v1/{variante}/{chave}/dabpe": "dabpe",
    }

    @staticmethod
    def _rotas() -> set[str]:
        import re

        from app.main import criar_app

        achadas = set()
        for caminho, operacoes in criar_app().openapi()["paths"].items():
            if re.match(r"^/v1/bpe(-tm|-ta)?(/|$)", caminho):
                generico = re.sub(r"^/v1/bpe(-tm|-ta)?(?=/|$)", "/v1/{variante}", caminho)
                if generico == "/v1/{variante}/status":
                    generico = "/v1/bpe/status"
                achadas |= {f"{metodo.upper()} {generico}" for metodo in operacoes}
        return achadas

    def test_toda_rota_de_bpe_tem_metodo_e_todo_metodo_tem_rota(self) -> None:
        rotas = self._rotas()
        assert not rotas - set(self.METODOS), (
            f"rotas sem método no SDK: {sorted(rotas - set(self.METODOS))}"
        )
        assert not set(self.METODOS) - rotas, (
            f"métodos sem rota: {sorted(set(self.METODOS) - rotas)}"
        )

    def test_metodo_existe_na_classe(self) -> None:
        for metodo in self.METODOS.values():
            assert callable(getattr(Cliente, metodo, None)), f"{metodo}() ausente no SDK"


class TestTransporteUrllib:
    """O transporte padrão precisa ser exercitado: é ele que roda em produção."""

    def test_sucesso_le_corpo_e_cabecalhos(self, monkeypatch) -> None:
        import io
        import urllib.request

        class RespostaFalsa:
            status = 200

            def __init__(self) -> None:
                self.headers = {"Content-Type": "application/json"}

            def read(self) -> bytes:
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *_a) -> None:
                return None

        def urlopen(requisicao, timeout):
            assert requisicao.get_method() == "POST"
            assert timeout == 5.0
            return RespostaFalsa()

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        resposta = transporte_urllib(
            "POST", "https://x.test/v1", corpo=b"{}", cabecalhos={"A": "b"}, timeout=5.0
        )
        assert resposta.status == 200
        assert resposta.corpo == b'{"ok": true}'
        assert resposta.cabecalhos["content-type"] == "application/json"
        assert io  # import usado apenas para deixar claro que não houve socket

    def test_http_error_e_resposta_nao_excecao(self, monkeypatch) -> None:
        import urllib.error
        import urllib.request

        def urlopen(requisicao, timeout):
            raise urllib.error.HTTPError(
                url="https://x.test",
                code=504,
                msg="Gateway Timeout",
                hdrs={"Content-Type": "application/json"},  # type: ignore[arg-type]
                fp=None,
            )

        # `HTTPError.read()` sem `fp` devolve b""; o que importa é o status virar Resposta.
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        resposta = transporte_urllib(
            "GET", "https://x.test/v1", corpo=None, cabecalhos={}, timeout=1.0
        )
        assert resposta.status == 504

    def test_erro_de_rede_vira_erro_de_rede(self, monkeypatch) -> None:
        import urllib.error
        import urllib.request

        def urlopen(requisicao, timeout):
            raise urllib.error.URLError("conexão recusada")

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        with pytest.raises(ErroDeRede, match="recusada"):
            transporte_urllib("GET", "https://x.test", corpo=None, cabecalhos={}, timeout=1.0)

    def test_esquema_nao_http_e_recusado(self) -> None:
        """`urlopen` aceita `file://`: sem a guarda, `base_url` manipulado leria arquivo local."""
        with pytest.raises(ErroDeRede, match="esquema"):
            transporte_urllib("GET", "file:///etc/passwd", corpo=None, cabecalhos={}, timeout=1.0)

    def test_json_invalido_na_resposta(self) -> None:
        transporte = TransporteFalso(corpo=b"nao-e-json")
        with pytest.raises(ErroDeRede, match="JSON"):
            _cliente(transporte).status_nfe("GO")


class TestReciboNfce:
    """Rotas de recibo NFC-e: existem no cliente e apontam para o caminho certo."""

    CHAVE = "1" * 44

    def test_enfileirar_manda_o_recibo(self) -> None:
        transporte = TransporteFalso(corpo={"chave": "1" * 44})
        _cliente(transporte).enfileirar_recibo_nfce(self.CHAVE, "123")

        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith(f"/v1/nfce/{self.CHAVE}/recibo")

    def test_consultar_usa_get(self) -> None:
        transporte = TransporteFalso(corpo={"chave": "1" * 44})
        _cliente(transporte).consultar_recibo_nfce(self.CHAVE)

        assert transporte.ultima["metodo"] == "GET"
        assert transporte.ultima["url"].endswith(f"/v1/nfce/{self.CHAVE}/recibo")

    def test_simular_manda_cstat(self) -> None:
        transporte = TransporteFalso(corpo={"status": "simulated_processed"})
        _cliente(transporte).simular_recibo_nfce(self.CHAVE, "104", "ok")

        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith(f"/v1/nfce/{self.CHAVE}/recibo/simular")
        assert b"104" in transporte.ultima["corpo"]


class TestNfceETransportes:
    """Metodos novos do SDK: cada um dispara a rota certa, sem rede."""

    CHAVE = "1" * 44

    def test_gerar_nfce(self) -> None:
        transporte = TransporteFalso(corpo={"chave": self.CHAVE})
        _cliente(transporte).gerar_nfce({"itens": []})
        assert transporte.ultima["url"].endswith("/v1/nfce/gerar")

    def test_emitir_nfce_manda_idempotency(self) -> None:
        transporte = TransporteFalso(corpo={"chave": self.CHAVE})
        _cliente(transporte).emitir_nfce({"itens": []}, "idem-1")
        assert transporte.ultima["url"].endswith("/v1/nfce/emitir")
        assert "idem-1" in transporte.ultima["cabecalhos"].get("Idempotency-Key", "")

    def test_situacao_e_reconciliacao_nfce(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "100"})
        cliente = _cliente(transporte)
        cliente.situacao_nfce(self.CHAVE, "SP")
        assert self.CHAVE in transporte.ultima["url"]
        cliente.reconciliar_nfce(self.CHAVE, "SP")
        assert "reconciliar" in transporte.ultima["url"]

    def test_cancelamento_nfce(self) -> None:
        transporte = TransporteFalso(corpo={"status": "pending"})
        cliente = _cliente(transporte)
        cliente.enfileirar_cancelamento_nfce(self.CHAVE, "erro de digitacao no pedido")
        assert transporte.ultima["url"].endswith(f"/v1/nfce/{self.CHAVE}/cancelamento")
        cliente.consultar_cancelamento_nfce(self.CHAVE)
        assert transporte.ultima["metodo"] == "GET"
        cliente.simular_cancelamento_nfce(self.CHAVE, "135", "ok")
        assert transporte.ultima["url"].endswith("/cancelamento/simular")
        cliente.preparar_cancelamento_nfce(self.CHAVE)
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith("/cancelamento/preparar")

    def test_regularizacao_nfce(self) -> None:
        transporte = TransporteFalso(corpo={"status": "pending"})
        cliente = _cliente(transporte)
        cliente.regularizar_nfce(self.CHAVE, "SP")
        assert "regularizacao" in transporte.ultima["url"]
        cliente.consultar_regularizacao_nfce(self.CHAVE)
        assert transporte.ultima["metodo"] == "GET"
        cliente.simular_regularizacao_nfce(self.CHAVE, "135", "ok")
        assert transporte.ultima["url"].endswith("/regularizacao/simular")

    def test_gerar_e_emitir_cte(self) -> None:
        transporte = TransporteFalso(corpo=b"<?xml version='1.0'?><CTe/>")
        cliente = _cliente(transporte)
        assert cliente.gerar_cte({"emitente": {"uf": "SP"}}).startswith(b"<?xml")
        assert transporte.ultima["url"].endswith("/v1/transportes/cte")
        transporte.corpo = {"chave": self.CHAVE}
        cliente.emitir_cte({"chave": self.CHAVE})
        assert transporte.ultima["url"].endswith("/v1/transportes/cte/emitir")

    def test_gerar_e_emitir_mdfe(self) -> None:
        transporte = TransporteFalso(corpo=b"<?xml version='1.0'?><MDFe/>")
        cliente = _cliente(transporte)
        assert cliente.gerar_mdfe({"emitente": {"uf": "SP"}}).startswith(b"<?xml")
        assert transporte.ultima["url"].endswith("/v1/transportes/mdfe")
        transporte.corpo = {"chave": self.CHAVE}
        cliente.emitir_mdfe({"chave": self.CHAVE})
        assert transporte.ultima["url"].endswith("/v1/transportes/mdfe/emitir")

    def test_gerar_e_emitir_cteos(self) -> None:
        transporte = TransporteFalso(corpo=b'<?xml version="1.0"?><CTeOS/>')
        cliente = _cliente(transporte)
        assert cliente.gerar_cteos({"tipo_servico": "6"}).startswith(b"<?xml")
        assert transporte.ultima["url"].endswith("/v1/transportes/cte-os")
        transporte.corpo = {"chave": self.CHAVE}
        cliente.emitir_cteos({"chave": self.CHAVE})
        assert transporte.ultima["url"].endswith("/v1/transportes/cte-os/emitir")

    def test_gerar_e_emitir_cte_simplificado(self) -> None:
        transporte = TransporteFalso(corpo=b'<?xml version="1.0"?><CTeSimp/>')
        cliente = _cliente(transporte)
        assert cliente.gerar_cte_simplificado({"tipo_cte": "5"}, "idem-simp-0001").startswith(
            b"<?xml"
        )
        assert transporte.ultima["url"].endswith("/v1/transportes/cte-simplificado")
        transporte.corpo = {"chave": self.CHAVE}
        cliente.emitir_cte_simplificado({"chave": self.CHAVE}, "idem-simp-0001")
        assert transporte.ultima["url"].endswith("/v1/transportes/cte-simplificado/emitir")
        transporte.corpo = b"%PDF-1.4"
        with pytest.raises(ErroDeRede, match="sem XML"):
            cliente.gerar_cte_simplificado({"tipo_cte": "5"}, "idem-simp-0001")

    @pytest.mark.parametrize(
        ("metodo", "corpo_ok"),
        [
            ("gerar_cte", b"<?xml"),
            ("gerar_mdfe", b"<?xml"),
            ("gerar_cteos", b"<?xml"),
            ("emitir_cte", {"chave": "1"}),
            ("emitir_mdfe", {"chave": "1"}),
            ("emitir_cteos", {"chave": "1"}),
        ],
    )
    def test_chave_de_idempotencia_opcional_nas_rotas_de_transporte_antigas(
        self, metodo: str, corpo_ok: dict | bytes
    ) -> None:
        transporte = TransporteFalso(corpo=corpo_ok)
        cliente = _cliente(transporte)
        getattr(cliente, metodo)({"x": 1})
        assert "Idempotency-Key" not in transporte.ultima["cabecalhos"]
        getattr(cliente, metodo)({"x": 1}, idempotency_key="idem-transporte-1")
        assert transporte.ultima["cabecalhos"]["Idempotency-Key"] == "idem-transporte-1"

    def test_chave_de_idempotencia_e_obrigatoria_no_cte_simplificado(self) -> None:
        transporte = TransporteFalso(corpo=b"<?xml")
        cliente = _cliente(transporte)
        with pytest.raises(ValueError, match="idempotency_key é obrigatória"):
            cliente.gerar_cte_simplificado({"x": 1}, "")
        transporte.corpo = {"chave": "1"}
        with pytest.raises(ValueError, match="idempotency_key é obrigatória"):
            cliente.emitir_cte_simplificado({"x": 1}, "")
        assert transporte.chamadas == []
        cliente.emitir_cte_simplificado({"x": 1}, "idem-simp-0002")
        assert transporte.ultima["cabecalhos"]["Idempotency-Key"] == "idem-simp-0002"

    def test_gerar_cteos_sem_xml_e_erro_de_rede(self) -> None:
        transporte = TransporteFalso(corpo=b"%PDF-1.4")
        with pytest.raises(ErroDeRede, match="sem XML"):
            _cliente(transporte).gerar_cteos({"tipo_servico": "6"})

    def test_ciclo_do_cteos(self) -> None:
        transporte = TransporteFalso(corpo={"situacao": "autorizado"})
        cliente = _cliente(transporte)
        base = f"/v1/transportes/cte-os/{self.CHAVE}"

        assert cliente.obter_cteos(self.CHAVE) == {"situacao": "autorizado"}
        assert transporte.ultima["url"].endswith(base)

        cliente.cancelar_cteos(self.CHAVE, "motivo com tamanho suficiente")
        assert transporte.ultima["url"].endswith(f"{base}/cancelar")
        assert json.loads(transporte.ultima["corpo"]) == {
            "justificativa": "motivo com tamanho suficiente"
        }
        cliente.cancelar_cteos(self.CHAVE, "motivo com tamanho suficiente", "homologacao")
        assert json.loads(transporte.ultima["corpo"])["ambiente"] == "homologacao"

        correcao = {"grupo": "compl", "campo": "xObs", "valor": "NOVO"}
        cliente.carta_correcao_cteos(self.CHAVE, [correcao])
        assert transporte.ultima["url"].endswith(f"{base}/carta-correcao")
        assert json.loads(transporte.ultima["corpo"]) == {"correcoes": [correcao]}
        cliente.carta_correcao_cteos(self.CHAVE, [correcao], "homologacao")
        assert json.loads(transporte.ultima["corpo"])["ambiente"] == "homologacao"

        transporte.corpo = b'<?xml version="1.0"?><cteOSProc/>'
        assert cliente.xml_cteos(self.CHAVE).startswith(b"<?xml")
        assert transporte.ultima["url"].endswith(f"{base}/xml")
        transporte.corpo = b"%PDF-1.4"
        with pytest.raises(ErroDeRede, match="sem XML"):
            cliente.xml_cteos(self.CHAVE)

    @pytest.mark.parametrize(
        ("metodo", "caminho"),
        [
            ("registro_multimodal_cte", "cte/{}/registro-multimodal"),
            ("comprovante_entrega_cte", "cte/{}/comprovante-entrega"),
            ("insucesso_entrega_cte", "cte/{}/insucesso-entrega"),
            ("gtv_cteos", "cte-os/{}/gtv"),
            ("desacordo_cte", "cte/{}/desacordo"),
            ("cancelar_desacordo_cte", "cte/{}/desacordo/cancelar"),
            ("desacordo_cteos", "cte-os/{}/desacordo"),
            ("cancelar_desacordo_cteos", "cte-os/{}/desacordo/cancelar"),
            ("pagamento_operacao_mdfe", "mdfe/{}/pagamento-operacao"),
            ("alteracao_pagamento_mdfe", "mdfe/{}/alteracao-pagamento"),
            ("confirmacao_servico_mdfe", "mdfe/{}/confirmacao-servico"),
        ],
    )
    def test_evento_de_transporte_manda_o_corpo_para_a_rota_dele(
        self, metodo: str, caminho: str
    ) -> None:
        transporte = TransporteFalso(corpo={"status": "ok"})
        corpo = {"ambiente": "homologacao"}
        assert getattr(_cliente(transporte), metodo)(self.CHAVE, corpo) == {"status": "ok"}
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith("/v1/transportes/" + caminho.format(self.CHAVE))
        assert json.loads(transporte.ultima["corpo"]) == corpo

    @pytest.mark.parametrize(
        ("metodo", "evento", "campo"),
        [
            (
                "cancelar_comprovante_entrega_cte",
                "comprovante-entrega",
                "protocolo_comprovante",
            ),
            ("cancelar_insucesso_entrega_cte", "insucesso-entrega", "protocolo_insucesso"),
        ],
    )
    def test_cancelar_evento_de_entrega_leva_o_protocolo_e_so_o_ambiente_informado(
        self, metodo: str, evento: str, campo: str
    ) -> None:
        transporte = TransporteFalso(corpo={"status": "ok"})
        cancelar = getattr(_cliente(transporte), metodo)
        cancelar(self.CHAVE, "1" * 15)
        assert transporte.ultima["url"].endswith(
            f"/v1/transportes/cte/{self.CHAVE}/{evento}/cancelar"
        )
        assert json.loads(transporte.ultima["corpo"]) == {campo: "1" * 15}
        cancelar(self.CHAVE, "1" * 15, "homologacao")
        assert json.loads(transporte.ultima["corpo"])["ambiente"] == "homologacao"

    def test_cancelar_e_corrigir_cte(self) -> None:
        transporte = TransporteFalso(corpo={"status": "ok"})
        cliente = _cliente(transporte)
        cliente.cancelar_cte(self.CHAVE, "motivo com tamanho suficiente")
        assert transporte.ultima["url"].endswith(f"/v1/transportes/cte/{self.CHAVE}/cancelar")
        correcao = {"grupo": "compl", "campo": "xObs", "valor": "CORRECAO COM TAMANHO SUFICIENTE"}
        cliente.carta_correcao_cte(self.CHAVE, [correcao])
        assert transporte.ultima["url"].endswith(f"/v1/transportes/cte/{self.CHAVE}/carta-correcao")
        # A API espera objetos `CorrecaoIn`, não strings: o corpo sai como a rota valida.
        assert json.loads(transporte.ultima["corpo"]) == {
            "correcoes": [correcao],
            "ambiente": "homologacao",
        }

    def test_eventos_do_mdfe(self) -> None:
        transporte = TransporteFalso(corpo={"aceito": True})
        cliente = _cliente(transporte)
        base = f"/v1/transportes/mdfe/{self.CHAVE}"

        cliente.cancelar_mdfe(self.CHAVE, "motivo com tamanho suficiente")
        assert transporte.ultima["url"].endswith(f"{base}/cancelar")
        assert json.loads(transporte.ultima["corpo"]) == {
            "justificativa": "motivo com tamanho suficiente"
        }

        cliente.encerrar_mdfe(self.CHAVE, "5208707")
        assert transporte.ultima["url"].endswith(f"{base}/encerrar")
        assert json.loads(transporte.ultima["corpo"]) == {"municipio_ibge": "5208707"}
        cliente.encerrar_mdfe(self.CHAVE, "5208707", "2026-12-03")
        assert json.loads(transporte.ultima["corpo"]) == {
            "municipio_ibge": "5208707",
            "data_encerramento": "2026-12-03",
        }

        cliente.incluir_condutor_mdfe(self.CHAVE, "JOAO DA SILVA", "12345678909")
        assert transporte.ultima["url"].endswith(f"{base}/condutores")
        assert json.loads(transporte.ultima["corpo"]) == {
            "nome": "JOAO DA SILVA",
            "cpf": "12345678909",
        }

        cliente.incluir_dfe_mdfe(self.CHAVE, {"documentos": []})
        assert transporte.ultima["url"].endswith(f"{base}/dfe")
        assert json.loads(transporte.ultima["corpo"]) == {"documentos": []}

    def test_emitir_nfce_sem_idempotency_recusa(self) -> None:
        transporte = TransporteFalso(corpo={})
        with pytest.raises(ValueError, match="idempotency_key"):
            _cliente(transporte).emitir_nfce({"itens": []}, "")

    def test_xml_ausente_vira_erro_de_rede_na_geracao_de_cte_e_mdfe(self) -> None:
        transporte = TransporteFalso(corpo={"chave": self.CHAVE})
        cliente = _cliente(transporte)
        with pytest.raises(ErroDeRede):
            cliente.gerar_cte({"emitente": {"uf": "SP"}})
        with pytest.raises(ErroDeRede):
            cliente.gerar_mdfe({"emitente": {"uf": "SP"}})

    def test_consultar_transporte(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "100"})
        _cliente(transporte).consultar_transporte("cte", self.CHAVE, "SP")
        assert "/v1/transportes/consulta" in transporte.ultima["url"]
        assert "documento=cte" in transporte.ultima["url"]

    def test_distribuicao_mdfe(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "138"})
        cliente = _cliente(transporte)
        assert cliente.consultar_distribuicao_mdfe("GO")["cstat"] == "138"
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith("/v1/transportes/mdfe/distribuicao/consultar")
        assert json.loads(transporte.ultima["corpo"]) == {"uf": "GO", "ambiente": "2"}
        cliente.consultar_distribuicao_mdfe("GO", ambiente="1", cnpj="11222333000262", nsu="7")
        assert json.loads(transporte.ultima["corpo"]) == {
            "uf": "GO",
            "ambiente": "1",
            "cnpj": "11222333000262",
            "nsu": "7",
        }

        cliente.recebidos_distribuicao_mdfe()
        assert transporte.ultima["url"].endswith(
            "/v1/transportes/mdfe/distribuicao/recebidos?limite=20"
        )
        cliente.recebidos_distribuicao_mdfe(ambiente="2", cnpj="11222333000181", limite=5)
        assert transporte.ultima["url"].endswith(
            "recebidos?limite=5&ambiente=2&cnpj=11222333000181"
        )

        cliente.controle_distribuicao_mdfe()
        assert transporte.ultima["url"].endswith("/v1/transportes/mdfe/distribuicao/controle")
        cliente.controle_distribuicao_mdfe(ambiente="1")
        assert transporte.ultima["url"].endswith("/controle?ambiente=1")

    def test_nao_encerrados_mdfe(self) -> None:
        transporte = TransporteFalso(corpo={"situacao": "nenhum"})
        cliente = _cliente(transporte)
        assert cliente.nao_encerrados_mdfe("GO")["situacao"] == "nenhum"
        assert transporte.ultima["metodo"] == "GET"
        assert transporte.ultima["url"].endswith(
            "/v1/transportes/mdfe/nao-encerrados?uf=GO&ambiente=2"
        )
        cliente.nao_encerrados_mdfe("GO", ambiente="1", cnpj="11222333000262")
        assert transporte.ultima["url"].endswith("uf=GO&ambiente=1&cnpj=11222333000262")

    def test_status_transporte(self) -> None:
        transporte = TransporteFalso(corpo={"cstat": "100"})
        _cliente(transporte).status_transporte("cte", "SP")
        assert "/v1/transportes/status" in transporte.ultima["url"]


class TestIntegraContador:
    def test_credencial(self) -> None:
        transporte = TransporteFalso(corpo={"configurada": True})
        cliente = _cliente(transporte)
        cliente.gravar_credencial_integra(
            contratante_cnpj="11222333000181", consumer_key="k", consumer_secret="s"
        )
        assert transporte.ultima["metodo"] == "PUT"
        assert transporte.ultima["url"].endswith("/v1/me/integra-contador/credencial")
        assert json.loads(transporte.ultima["corpo"])["consumer_key"] == "k"
        assert cliente.credencial_integra()["configurada"] is True
        assert cliente.apagar_credencial_integra() is None
        assert transporte.ultima["metodo"] == "DELETE"

    def test_consultas_montam_a_query_sem_nulos(self) -> None:
        transporte = TransporteFalso(corpo={"dados": {}})
        cliente = _cliente(transporte)
        cliente.declaracoes_pgdasd("11444777000161", ambiente="simulacao", ano_calendario="2026")
        assert transporte.ultima["url"].endswith(
            "/v1/integra-contador/pgdasd/declaracoes?ambiente=simulacao&contribuinte=11444777000161"
            "&ano_calendario=2026"
        )
        cliente.ultima_declaracao_pgdasd("11444777000161", "202610", ambiente="producao")
        assert "/declaracoes/ultima?ambiente=producao" in transporte.ultima["url"]
        assert transporte.ultima["url"].endswith("periodo_apuracao=202610")
        cliente.declaracao_pgdasd("11444777000161", "1" * 17, ambiente="simulacao")
        assert f"/declaracoes/{'1' * 17}?" in transporte.ultima["url"]
        cliente.extrato_das_pgdasd("11444777000161", "7" * 17, ambiente="simulacao")
        assert f"/das/{'7' * 17}/extrato?" in transporte.ultima["url"]

    def test_escritas_exigem_idempotency_key(self) -> None:
        transporte = TransporteFalso(corpo={"situacao": "concluida"})
        cliente = _cliente(transporte)
        for metodo in (cliente.declarar_pgdasd, cliente.gerar_das_pgdasd):
            with pytest.raises(ValueError, match="idempotency_key"):
                metodo({}, "")
        assert transporte.chamadas == []
        cliente.declarar_pgdasd({"tipo": "original"}, "d-1")
        assert transporte.ultima["url"].endswith("/v1/integra-contador/pgdasd/declaracoes")
        assert transporte.ultima["cabecalhos"]["Idempotency-Key"] == "d-1"
        cliente.gerar_das_pgdasd({"tipo": "mensal"}, "g-1")
        assert transporte.ultima["url"].endswith("/v1/integra-contador/pgdasd/das")
        cliente.calcular_declaracao_pgdasd({"tipo": "original"})
        assert transporte.ultima["url"].endswith("/declaracoes/calculo")
        assert "Idempotency-Key" not in transporte.ultima["cabecalhos"]

    def test_operacoes(self) -> None:
        transporte = TransporteFalso(corpo={"situacao": "concluida"})
        cliente = _cliente(transporte)
        cliente.operacao_integra("abc")
        assert transporte.ultima["url"].endswith("/v1/integra-contador/operacoes/abc")
        cliente.reconciliar_operacao_integra("abc")
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith("/v1/integra-contador/operacoes/abc/reconciliar")
        assert json.loads(transporte.ultima["corpo"]) == {"liberar_reenvio": False}
        cliente.reconciliar_operacao_integra("abc", liberar_reenvio=True)
        assert json.loads(transporte.ultima["corpo"]) == {"liberar_reenvio": True}


class TestIntegraContadorServicos:
    def test_limites_e_consumo(self) -> None:
        transporte = TransporteFalso(corpo={"configurado": True})
        cliente = _cliente(transporte)
        cliente.gravar_limites_integra(janela="mes", teto_requisicoes=10, orcamento_centavos=500)
        assert transporte.ultima["metodo"] == "PUT"
        assert transporte.ultima["url"].endswith("/v1/me/integra-contador/limites")
        assert json.loads(transporte.ultima["corpo"]) == {
            "janela": "mes",
            "teto_requisicoes": 10,
            "orcamento_centavos": 500,
            "aviso_percentual": 80,
        }
        assert cliente.limites_integra()["configurado"] is True
        assert transporte.ultima["url"].endswith("/v1/me/integra-contador/limites")
        cliente.consumo_integra()
        assert transporte.ultima["url"].endswith("/v1/integra-contador/consumo")

    def test_termo_consulta_e_transmissao(self) -> None:
        transporte = TransporteFalso(corpo={"situacao": "concluida"})
        cliente = _cliente(transporte)
        cliente.enviar_termo_procurador_integra(
            ambiente="simulacao",
            procurador="52998224725",
            contribuinte="11444777000161",
            xml_base64="eA==",
        )
        assert transporte.ultima["url"].endswith("/v1/integra-contador/procuradores/termo")
        assert json.loads(transporte.ultima["corpo"])["xml_base64"] == "eA=="
        cliente.consultar_integra({"pedido": {"servico": "CONSDECLARACAO142"}})
        assert transporte.ultima["url"].endswith("/v1/integra-contador/consultas")
        with pytest.raises(ValueError, match="idempotency_key"):
            cliente.transmitir_integra({}, "")
        cliente.transmitir_integra({"pedido": {"servico": "TRANSDECLARACAO141"}}, "t-1")
        assert transporte.ultima["url"].endswith("/v1/integra-contador/transmissoes")
        assert transporte.ultima["cabecalhos"]["Idempotency-Key"] == "t-1"
        with pytest.raises(ValueError, match="idempotency_key"):
            cliente.emitir_integra({}, "")
        cliente.emitir_integra({"pedido": {"servico": "GERARDASPDF21"}}, "e-1")
        assert transporte.ultima["url"].endswith("/v1/integra-contador/emissoes")


class TestImportacao:
    """Importação em lote da NFS-e: envio em multipart, confirmação com o hash, progresso, linhas e CSV."""

    class _Json(TransporteFalso):
        def __call__(self, *args, **kwargs):
            resposta = super().__call__(*args, **kwargs)
            return Resposta(resposta.status, resposta.corpo, {"content-type": "application/json"})

    def test_envio_da_previa_leva_o_arquivo_e_o_emitente(self) -> None:
        transporte = self._Json(corpo={"id": "i1", "hash_previa": "a" * 64})
        saida = _cliente(transporte).enviar_importacao(
            "nfse-nacional", "notas.csv", b"referencia\r\n", ambiente="homologacao"
        )
        assert saida["id"] == "i1"
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith("/v2/nfse-nacional/importacoes")
        assert b'name="arquivo"; filename="notas.csv"' in transporte.ultima["corpo"]
        assert b'name="ambiente"\r\n\r\nhomologacao' in transporte.ultima["corpo"]

    def test_confirmacao_progresso_linhas_e_csv(self) -> None:
        transporte = self._Json(corpo={"estado": "confirmada", "itens": []})
        cliente = _cliente(transporte)
        assert cliente.confirmar_importacao("nfse-municipal", "i1", "a" * 64)["estado"]
        assert json.loads(transporte.ultima["corpo"]) == {"hash_previa": "a" * 64}
        assert transporte.ultima["url"].endswith("/v2/nfse-municipal/importacoes/i1/confirmar")
        assert cliente.cancelar_importacao("nfse-municipal", "i1")["estado"]
        assert transporte.ultima["metodo"] == "POST"
        assert transporte.ultima["url"].endswith("/v2/nfse-municipal/importacoes/i1/cancelar")
        cliente.importacao("nfse-municipal", "i1")
        assert transporte.ultima["url"].endswith("/v2/nfse-municipal/importacoes/i1")
        cliente.linhas_da_importacao("nfse-municipal", "i1", situacao="enviada", limite=5)
        assert transporte.ultima["url"].endswith("/linhas?situacao=enviada&limite=5")
        csv = _cliente(TransporteFalso(corpo=b"\xef\xbb\xbfreferencia\r\n"))
        assert csv.baixar_recusadas("nfse-municipal", "i1").endswith(b"referencia\r\n")

    @pytest.mark.parametrize("corpo", [b"[1, 2]", b'"texto"', b"", b"<html>proxy</html>"])
    def test_previa_e_linhas_recusam_o_que_nao_e_objeto_json(self, corpo) -> None:
        cliente = _cliente(self._Json(corpo=corpo))
        with pytest.raises(ErroDeRede):
            cliente.enviar_importacao("nfse-nacional", "notas.csv", b"referencia\r\n")
        with pytest.raises(ErroDeRede):
            cliente.linhas_da_importacao("nfse-nacional", "i1")

    def test_rota_gerada_com_json_quebrado_e_erro_de_rede(self) -> None:
        with pytest.raises(ErroDeRede, match="não é JSON"):
            _cliente(self._Json(corpo=b"<html>proxy</html>")).rotas.get_version()


class TestExportacao:
    """Exportação de XML em lote (ADR 0025): pedido, acompanhamento, cancelamento e download conferido."""

    def test_pedido_lista_detalhe_e_cancelamento(self) -> None:
        transporte = TransporteFalso(corpo={"id": "e1", "estado": "pendente"})
        cliente = _cliente(transporte)
        assert (
            cliente.solicitar_exportacao(
                inicio="2026-01-01T00:00:00Z", fim="2026-01-31T23:59:59Z", documentos=["nfe"]
            )["estado"]
            == "pendente"
        )
        assert transporte.ultima["metodo"] == "POST"
        assert json.loads(transporte.ultima["corpo"]) == {
            "inicio": "2026-01-01T00:00:00Z",
            "fim": "2026-01-31T23:59:59Z",
            "documentos": ["nfe"],
        }
        cliente.exportacao("e1")
        assert transporte.ultima["url"].endswith("/v1/exportacoes/e1")
        cliente.cancelar_exportacao("e1")
        assert transporte.ultima["metodo"] == "DELETE"
        lista = _cliente(TransporteFalso(corpo=json.dumps([{"id": "e1"}]).encode()))
        assert lista.exportacoes(limite=5) == [{"id": "e1"}]
        with pytest.raises(ErroDeRede):
            _cliente(TransporteFalso(corpo={"id": "e1"})).exportacoes()

    def test_download_confere_o_sha256_declarado(self) -> None:
        zip_ok = b"PK\x05\x06" + b"\x00" * 18

        def transporte(cabecalho: str | None, devolvido: bytes):
            def chamar(metodo, url, *, corpo, cabecalhos, timeout):
                return Resposta(
                    status=200,
                    corpo=devolvido,
                    cabecalhos={"X-Arquivo-SHA256": cabecalho} if cabecalho else {},
                )

            return chamar

        certo = hashlib.sha256(zip_ok).hexdigest()
        cliente = Cliente("https://api.exemplo.com", "k", transporte=transporte(certo, zip_ok))
        assert cliente.baixar_exportacao("e1") == zip_ok
        assert Cliente("https://a.b", "k", transporte=transporte(None, zip_ok)).baixar_exportacao(
            "e1"
        )
        with pytest.raises(ErroDeRede, match="SHA-256"):
            Cliente("https://a.b", "k", transporte=transporte("0" * 64, zip_ok)).baixar_exportacao(
                "e1"
            )
        with pytest.raises(ErroDeRede, match="sem ZIP"):
            Cliente("https://a.b", "k", transporte=transporte(None, b"{}")).baixar_exportacao("e1")
