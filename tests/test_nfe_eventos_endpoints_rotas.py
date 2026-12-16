"""Eventos da NF-e com o catálogo oficial carregado: a URL certa por UF e ambiente, pelas rotas reais.

O catálogo vem dos mesmos arquivos da carga (`data/endpoints_nfe_oficial.json`, pelo caminho de
`scripts.importar_catalogo`, e `data/endpoints_an.json`, como `scripts.registrar_endpoints_an`). O transporte é
simulado: nenhum endereço é chamado, só se registra para onde cada rota mandaria o envelope.

O endereço esperado vem do dado extraído da página (`data/nfe_servicos_oficial.json`: autorizador da UF e URL do
serviço `RecepcaoEvento`), e não da linha carregada — são dois caminhos que têm de concordar.

- cancelamento e carta de correção: UF do **emitente**, ambiente do **documento**;
- manifestação: Ambiente Nacional (`cOrgao` 90), qualquer que seja a UF da chave;
- eventos da RTC: SVRS, menos o 211122 (AN) — nunca a UF da chave;
- produção e homologação nunca se trocam;
- autorizador sem linha: 501 com a UF e o ambiente na mensagem; NFC-e (65) não tem linha de evento.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from app.catalogo import UFS, aplicar_endpoints_sefaz, planejar_endpoints_sefaz, validar_lote
from app.core.ufs import codigo_de
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, VersaoSOAP, WebserviceSefaz
from app.nfe import eventos_rtc
from sqlalchemy import delete

from notasbr.chave import montar_chave
from tests.eventos_rtc_comum import retorno_evento as retorno_evento_rtc
from tests.nfe_comum import habilitar_producao, retorno_evento
from tests.test_nfe_manifestacao_rota import retorno_evento as retorno_manifestacao

RAIZ = Path(__file__).resolve().parent.parent
NS = "http://www.portalfiscal.inf.br/nfe"
CNPJ = "11222333000181"
AMBIENTES = {"producao": "1", "homologacao": "2"}


def _dado() -> dict:
    return json.loads((RAIZ / "data" / "nfe_servicos_oficial.json").read_text(encoding="utf-8"))


def _url_da_pagina(autorizador: str, ambiente: str) -> str:
    """`RecepcaoEvento` do autorizador, como a página publica (já sem `?wsdl`)."""
    achadas = [
        s["url"]
        for s in _dado()["servicos"]
        if s["modelo"] == "55"
        and s["autorizador"] == autorizador
        and s["ambiente"] == ambiente
        and s["servico"] == "RecepcaoEvento"
    ]
    assert len(achadas) == 1
    return achadas[0]


def _url_esperada(uf: str, ambiente: str) -> str:
    return _url_da_pagina(_dado()["uf_autorizador"][uf], ambiente)


@pytest.fixture(autouse=True)
def _relogio_da_rtc(monkeypatch):
    monkeypatch.setattr(
        eventos_rtc, "_agora", lambda: datetime.fromisoformat("2027-01-18T12:00:00-03:00")
    )


@pytest.fixture(autouse=True)
async def _producao_habilitada(sessao_db, tenant_pronto) -> None:
    """Os endereços de produção são o assunto daqui; a recusa sem habilitação é de `test_producao_trava`."""
    await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "nfe")


@pytest.fixture
async def catalogo(sessao_db, tenant_pronto):
    """Troca as linhas de teste do `tenant_pronto` pelo catálogo da carga: NF-e oficial e Ambiente Nacional."""
    await sessao_db.execute(delete(WebserviceSefaz))
    linhas = json.loads((RAIZ / "data" / "endpoints_nfe_oficial.json").read_text(encoding="utf-8"))
    validas, erros = validar_lote(linhas)
    assert erros == []
    await aplicar_endpoints_sefaz(
        sessao_db, await planejar_endpoints_sefaz(sessao_db, validas), dry_run=False
    )
    for linha in json.loads((RAIZ / "data" / "endpoints_an.json").read_text(encoding="utf-8")):
        sessao_db.add(
            WebserviceSefaz(
                uf=linha["uf"],
                modelo=linha["modelo"],
                ambiente=linha["ambiente"],
                servico=ServicoSefaz(linha["servico"]),
                url=linha["url"],
                versao_soap=VersaoSOAP(linha["versao_soap"]),
                versao_layout=linha["versao_layout"],
                fonte_url=linha["fonte_url"],
                autorizador=linha["autorizador"],
            )
        )
    await sessao_db.commit()
    return linhas


def _chave(uf: str, numero: int) -> str:
    return montar_chave(
        c_uf=codigo_de(uf),
        aamm="2612",
        cnpj=CNPJ,
        modelo="55",
        serie=1,
        numero=numero,
        c_nf=f"{numero:08d}",
    )


def _xml_assinado(chave: str, uf: str) -> str:
    return (
        f'<?xml version="1.0" encoding="utf-8"?><NFe xmlns="{NS}"><infNFe Id="NFe{chave}" versao="4.00">'
        f"<emit><CNPJ>{CNPJ}</CNPJ><xNome>Empresa Teste</xNome><enderEmit><xLgr>Rua A</xLgr><nro>1</nro>"
        f"<xMun>Cidade</xMun><UF>{uf}</UF></enderEmit></emit></infNFe></NFe>"
    )


async def _documento(sessao, tenant_id, *, uf: str, ambiente: str, numero: int) -> str:
    chave = _chave(uf, numero)
    sessao.add(
        FiscalDocument(
            tenant_id=tenant_id,
            tipo_documento="nfe",
            ambiente=ambiente,
            chave=chave,
            numero=str(numero),
            serie="1",
            codigo_status="AUTORIZADA",
            protocolo="135260000000001",
            xml_assinado=_xml_assinado(chave, uf),
        )
    )
    await sessao.commit()
    return chave


@pytest.fixture
def envios(transporte_falso):
    """Cada envelope que a emissão/evento mandaria: (URL, corpo). O retorno acompanha a chave do pedido."""
    registrados: list[tuple[str, bytes]] = []

    async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        registrados.append((url, corpo))
        chave = re.search(rb"<chNFe>(\d{44})</chNFe>", corpo)
        assert chave is not None
        tipo = re.search(rb"<tpEvento>(\d{6})</tpEvento>", corpo)
        assert tipo is not None
        return retorno_evento(chave=chave.group(1).decode(), tipo=tipo.group(1).decode())

    transporte_falso["impl"] = capturar
    return registrados


class TestCancelamentoECartaDeCorrecao:
    async def test_cancelamento_vai_ao_autorizador_da_uf_do_emitente_em_cada_ambiente(
        self, cliente, tenant_pronto, sessao_db, catalogo, envios
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        esperados: list[str] = []
        numero = 0
        for uf in sorted(UFS):
            for ambiente in AMBIENTES:
                numero += 1
                chave = await _documento(
                    sessao_db, tenant_id, uf=uf, ambiente=ambiente, numero=numero
                )
                resposta = await cliente.post(
                    f"/v1/nfe/{chave}/cancelar",
                    json={"justificativa": "Cliente desistiu da compra antes da entrega"},
                    headers=tenant_pronto["cabecalho"],
                )
                assert resposta.status_code == 200, (uf, ambiente, resposta.text)
                esperados.append(_url_esperada(uf, AMBIENTES[ambiente]))
        assert [url for url, _ in envios] == esperados
        assert len(esperados) == 54

    async def test_producao_e_homologacao_nunca_se_trocam(
        self, cliente, tenant_pronto, sessao_db, catalogo, envios
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        for numero, (uf, ambiente) in enumerate(
            [("GO", "producao"), ("GO", "homologacao"), ("AC", "producao"), ("MA", "homologacao")],
            start=1,
        ):
            chave = await _documento(sessao_db, tenant_id, uf=uf, ambiente=ambiente, numero=numero)
            await cliente.post(
                f"/v1/nfe/{chave}/cancelar",
                json={"justificativa": "Cliente desistiu da compra antes da entrega"},
                headers=tenant_pronto["cabecalho"],
            )
        urls = [url for url, _ in envios]
        assert urls == [
            "https://nfe.sefaz.go.gov.br/nfe/services/NFeRecepcaoEvento4",
            "https://homolog.sefaz.go.gov.br/nfe/services/NFeRecepcaoEvento4",
            "https://nfe.svrs.rs.gov.br/ws/recepcaoevento/recepcaoevento4.asmx",
            "https://hom.sefazvirtual.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx",
        ]
        # o `tpAmb` do XML acompanha o ambiente do documento e o host (homologação nunca vai a host de produção)
        tp = [re.search(rb"<tpAmb>(\d)</tpAmb>", corpo)[1] for _, corpo in envios]  # type: ignore[index]
        assert tp == [b"1", b"2", b"1", b"2"]

    async def test_carta_de_correcao_vai_ao_mesmo_endereco_do_cancelamento(
        self, cliente, tenant_pronto, sessao_db, catalogo, envios
    ) -> None:
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        casos = [
            ("SP", "homologacao"),
            ("RS", "producao"),
            ("AC", "homologacao"),
            ("MA", "producao"),
        ]
        for numero, (uf, ambiente) in enumerate(casos, start=1):
            chave = await _documento(sessao_db, tenant_id, uf=uf, ambiente=ambiente, numero=numero)
            resposta = await cliente.post(
                f"/v1/nfe/{chave}/carta-correcao",
                json={"correcao": "Correcao do endereco de entrega do destinatario"},
                headers=tenant_pronto["cabecalho"],
            )
            assert resposta.status_code == 200, resposta.text
        assert [url for url, _ in envios] == [
            _url_esperada(uf, AMBIENTES[ambiente]) for uf, ambiente in casos
        ]

    async def test_uf_sem_linha_e_501_com_uf_e_ambiente_na_mensagem(
        self, cliente, tenant_pronto, sessao_db, catalogo, envios
    ) -> None:
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.uf == "SP",
                WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
                WebserviceSefaz.ambiente == "2",
            )
        )
        await sessao_db.commit()
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        sem_linha = await _documento(
            sessao_db, tenant_id, uf="SP", ambiente="homologacao", numero=1
        )
        com_linha = await _documento(sessao_db, tenant_id, uf="SP", ambiente="producao", numero=2)
        corpo = {"justificativa": "Cliente desistiu da compra antes da entrega"}

        recusada = await cliente.post(
            f"/v1/nfe/{sem_linha}/cancelar", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert recusada.status_code == 501
        assert recusada.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "UF SP" in recusada.json()["detail"] and "homologacao" in recusada.json()["detail"]
        assert envios == []

        aceita = await cliente.post(
            f"/v1/nfe/{com_linha}/cancelar", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert aceita.status_code == 200
        assert [url for url, _ in envios] == [_url_esperada("SP", "1")]


@pytest.fixture
def transporte_da_manifestacao(app_teste):
    from app.api.v1 import nfe_manifestacao

    registrados: list[str] = []

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            registrados.append(url)
            return retorno_manifestacao()

    app_teste.dependency_overrides[nfe_manifestacao.obter_transporte] = lambda: Duble()
    yield registrados
    app_teste.dependency_overrides.pop(nfe_manifestacao.obter_transporte, None)


class TestManifestacao:
    @pytest.mark.parametrize("uf_da_chave", ["GO", "AC", "SP", "MA"])
    async def test_vai_ao_ambiente_nacional_qualquer_que_seja_a_uf_da_chave(
        self, uf_da_chave, cliente, tenant_pronto, catalogo, transporte_da_manifestacao
    ) -> None:
        chave = _chave(uf_da_chave, 7)
        for ambiente in ("1", "2"):
            resposta = await cliente.post(
                f"/v1/nfe/{chave}/manifestar",
                json={"tipo": "210210", "ambiente": ambiente},
                headers=tenant_pronto["cabecalho"],
            )
            assert resposta.status_code == 200, resposta.text
        assert transporte_da_manifestacao == [
            "https://www.nfe.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx",
            "https://hom1.nfe.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx",
        ]
        assert transporte_da_manifestacao == [
            _url_da_pagina("AN", "1"),
            _url_da_pagina("AN", "2"),
        ]

    async def test_sem_linha_do_an_e_501_citando_an_e_o_ambiente(
        self, cliente, tenant_pronto, sessao_db, catalogo, transporte_da_manifestacao
    ) -> None:
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.uf == "AN",
                WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
                WebserviceSefaz.ambiente == "1",
            )
        )
        await sessao_db.commit()
        resposta = await cliente.post(
            f"/v1/nfe/{_chave('GO', 7)}/manifestar",
            json={"tipo": "210210", "ambiente": "1"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 501
        assert "AN no ambiente 1" in resposta.json()["detail"]
        assert transporte_da_manifestacao == []


@pytest.fixture
def transporte_da_rtc(app_teste):
    from app.api.v1 import nfe_eventos_rtc

    registrados: list[str] = []

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            registrados.append(url)
            tipo = re.search(rb"<tpEvento>(\d{6})</tpEvento>", corpo)
            assert tipo is not None
            return retorno_evento_rtc(tipo=tipo.group(1).decode())

    app_teste.dependency_overrides[nfe_eventos_rtc.obter_transporte] = lambda: Duble()
    yield registrados
    app_teste.dependency_overrides.pop(nfe_eventos_rtc.obter_transporte, None)


class TestEventoRtc:
    @pytest.mark.parametrize("uf_da_chave", ["GO", "AM", "AC"])
    async def test_evento_da_reforma_vai_a_svrs_e_nunca_a_uf_da_chave(
        self, uf_da_chave, cliente, tenant_pronto, catalogo, transporte_da_rtc
    ) -> None:
        chave = _chave(uf_da_chave, 9)
        for ambiente in ("1", "2"):
            resposta = await cliente.post(
                f"/v1/nfe/{chave}/eventos-rtc",
                json={
                    "tipo": "112150",
                    "data_previsao_entrega": "2027-02-01",
                    "ambiente": ambiente,
                },
                headers=tenant_pronto["cabecalho"],
            )
            assert resposta.status_code == 200, resposta.text
        assert transporte_da_rtc == [
            "https://nfe.svrs.rs.gov.br/ws/recepcaoevento/recepcaoevento4.asmx",
            "https://nfe-homologacao.svrs.rs.gov.br/ws/recepcaoevento/recepcaoevento4.asmx",
        ]
        assert transporte_da_rtc == [_url_da_pagina("SVRS", "1"), _url_da_pagina("SVRS", "2")]

    async def test_211122_vai_ao_ambiente_nacional(
        self, cliente, tenant_pronto, catalogo, transporte_da_rtc
    ) -> None:
        for ambiente in ("1", "2"):
            resposta = await cliente.post(
                f"/v1/nfe/{_chave('SP', 3)}/eventos-rtc",
                json={
                    "tipo": "211122",
                    "tipo_autor": "2",
                    "uf_autor": "SP",
                    "creditos_cbs": [{"numero_item": "1", "valor": "12.30"}],
                    "ambiente": ambiente,
                },
                headers=tenant_pronto["cabecalho"],
            )
            assert resposta.status_code == 200, resposta.text
        assert transporte_da_rtc == [_url_da_pagina("AN", "1"), _url_da_pagina("AN", "2")]

    async def test_sem_linha_da_svrs_e_501(
        self, cliente, tenant_pronto, sessao_db, catalogo, transporte_da_rtc
    ) -> None:
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.autorizador == "SVRS",
                WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
                WebserviceSefaz.ambiente == "2",
            )
        )
        await sessao_db.commit()
        resposta = await cliente.post(
            f"/v1/nfe/{_chave('GO', 9)}/eventos-rtc",
            json={"tipo": "112150", "data_previsao_entrega": "2027-02-01", "ambiente": "2"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 501
        assert "SVRS no ambiente 2" in resposta.json()["detail"]
        assert transporte_da_rtc == []

    async def test_linhas_da_svrs_tem_uma_unica_url_por_ambiente(self, sessao_db, catalogo) -> None:
        """A regra da rota (`_url_svrs`) exige uma URL só: a carga oficial a satisfaz nos dois ambientes."""
        from app.api.v1.nfe_eventos_rtc import _url_svrs

        assert await _url_svrs(sessao_db, ambiente="1") == _url_da_pagina("SVRS", "1")
        assert await _url_svrs(sessao_db, ambiente="2") == _url_da_pagina("SVRS", "2")


class TestNfce:
    async def test_uf_sem_fonte_oficial_da_nfce_nao_herda_o_endereco_do_55_nem_a_svrs(
        self, sessao_db, catalogo
    ) -> None:
        """Só AM, GO, MS, MT, PR, RS e SP têm linha oficial de NFC-e (`tests/test_nfce_eventos_endpoints_rotas.py`).

        As outras UF recusam com 501 citando o modelo, mesmo existindo a linha do 55 (e, para AC, a da SVRS).
        """
        from app.api.v2.documentos import _url
        from app.core.catalogo_erros import ErroDeCliente

        for uf in ("AC", "BA", "MG", "PE", "MA"):
            with pytest.raises(ErroDeCliente) as erro:
                await _url(
                    sessao_db,
                    ambiente="homologacao",
                    modelo="65",
                    uf=uf,
                    servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
                )
            assert erro.value.codigo.name == "TRANSMISSAO_NAO_DISPONIVEL"
            assert f"modelo 65 para {uf}" in erro.value.detalhe
            assert await _url(
                sessao_db,
                ambiente="homologacao",
                modelo="55",
                uf=uf,
                servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
            ) == _url_esperada(uf, "2")
