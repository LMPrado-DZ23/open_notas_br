"""NF-e recebida pelas rotas reais: distribuição DF-e e manifestação do destinatário (prova de integração).

Rota HTTP `/v2/recebidos`, PostgreSQL real, transporte falso com respostas montadas no XSD oficial
(`tests/recebidos_comum.py`). O que se prova aqui, e que os testes de serviço provavam só abaixo da rota:

1. **NSU contínuo**: cada `distNSU` parte do `ultNSU` gravado pelo anterior (0 → 2 → 4), e o controle exposto
   pela API anda junto; um `ultNSU` menor que o pedido não faz o controle voltar;
2. **retomada após falha no meio do lote**: a gravação cai no terceiro de quatro documentos; a rota não deixa
   nada (nem documento, nem visão por chave, nem controle), e o mesmo pedido grava os quatro uma vez;
3. **espera persistida**: 137 grava uma hora e a próxima chamada é `429` sem tocar o transporte; 656 barra o
   `distNSU` e o `consNSU`, retoma do `ultNSU` dele registrando o intervalo pulado (NT 2014.002 §3.11.4.1) e, passada a
   hora, o pedido sai desse NSU;
4. **dois workers**: duas instâncias da aplicação, cada uma com o seu cliente e a sua conexão de banco,
   sincronizam o mesmo interessado ao mesmo tempo. A segunda encontra a vez ocupada (evento observado, sem
   relógio), espera, e pede a partir do que a primeira gravou: nenhum NSU em dobro, nenhum regresso;
5. **manifestação** nos quatro tipos (210200, 210210, 210220, 210240): o `envEvento` que sai valida no
   `envConfRecebto_v1.00.xsd`, a assinatura confere com o certificado do tenant (sem signxml), e o registro
   sobrevive a descartar o pool; outro tenant não manifesta a nota alheia (404).

Nada sai da máquina: transporte falso, sem Ambiente Nacional real.
"""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.api.v2 import recebidos as rota
from app.db.models.distribuicao_dfe import DistribuicaoDfeDocumento
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.invoice import NfeManifestacao
from app.db.models.webservice_sefaz import ServicoSefaz, VersaoSOAP, WebserviceSefaz
from app.db.session import dispose_engine, obter_sessionmaker
from app.recebidos import repositorio
from httpx import ASGITransport, AsyncClient
from lxml import etree
from sqlalchemy import func, select

from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import (
    NS,
    URL_DIST_HOMOLOGACAO,
    URL_EVENTO_HOMOLOGACAO,
    chave,
    res_nfe,
    ret_dist,
    ret_env_evento,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.trava_controlada import ate
from tests.verificacao_xmldsig import (
    AssinaturaInvalida,
    adulterar_um_byte,
    certificado_der,
    erros_xsd,
    verificar_assinatura,
)

AGORA = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)
#: Uma hora contada da resposta, mais a folga de 2 minutos.
ESPERA = timedelta(hours=1, minutes=2)
JUSTIFICATIVA = "Mercadoria nunca foi encomendada por esta empresa"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"


@pytest.fixture
async def endpoints_an(sessao_db):
    """Endpoints do Ambiente Nacional do mesmo arquivo que o seed usa (`data/endpoints_an.json`)."""
    for linha in json.loads(Path("data/endpoints_an.json").read_text(encoding="utf-8")):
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


class _AmbienteNacional:
    """AN de mentira: serve a `base` de NSUs a partir do `ultNSU` pedido, ou a fila `roteiro` se houver."""

    def __init__(self, base: dict[int, bytes] | None = None, *, por_lote: int = 2) -> None:
        self.base = base or {}
        self.por_lote = por_lote
        self.roteiro: list[bytes] = []
        self.eventos: list[bytes] = []
        self.pedidos: list[tuple[str, bytes]] = []
        #: Segura a primeira consulta "na rede" até o teste liberar (dois workers).
        self.segurar: asyncio.Event | None = None
        self.na_rede = asyncio.Event()

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.pedidos.append((url, corpo))
        if url == URL_EVENTO_HOMOLOGACAO:
            return self.eventos.pop(0)
        assert url == URL_DIST_HOMOLOGACAO, url
        if self.segurar is not None:
            segurar, self.segurar = self.segurar, None
            self.na_rede.set()
            await segurar.wait()
        if self.roteiro:
            return self.roteiro.pop(0)
        pedido = int(etree.fromstring(corpo).findtext(f".//{{{NS}}}ultNSU") or "0")
        maximo = max(self.base, default=0)
        nsus = sorted(nsu for nsu in self.base if nsu > pedido)[: self.por_lote]
        if not nsus:
            return ret_dist("137", ult=pedido, maximo=maximo, motivo="Nenhum documento localizado")
        return ret_dist(
            "138", ult=nsus[-1], maximo=maximo, docs=tuple((n, self.base[n]) for n in nsus)
        )

    def ult_nsu_pedidos(self) -> list[str | None]:
        """`ultNSU` de cada `distNSU` (ou `NSU` do `consNSU`), na ordem em que saíram."""
        saida = []
        for url, corpo in self.pedidos:
            if url != URL_DIST_HOMOLOGACAO:
                continue
            raiz = etree.fromstring(corpo)
            saida.append(
                raiz.findtext(f".//{{{NS}}}ultNSU") or f"cons:{raiz.findtext(f'.//{{{NS}}}NSU')}"
            )
        return saida


def _ligar(app, autorizador: _AmbienteNacional, relogio: dict) -> None:
    app.dependency_overrides[rota.obter_transporte] = lambda: autorizador
    app.dependency_overrides[rota.agora] = lambda: relogio["agora"]
    app.dependency_overrides[rota.relogio_da_resposta] = lambda: lambda: relogio["agora"]


@pytest.fixture
def relogio() -> dict:
    return {"agora": AGORA}


@pytest.fixture
async def destinatario(cliente, endpoints_an) -> dict:
    """Tenant com escopo e A1 de TESTE gerado aqui (o DER fica para conferir a assinatura)."""
    dados = await tenant_com_escopo(cliente)
    pfx = gerar_pfx()
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", pfx, "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=dados["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    return {**dados, "cert_der": certificado_der(pfx, SENHA.decode())}


async def _sincronizar(cliente, cabecalho, **corpo):
    return await cliente.post("/v2/recebidos/sincronizar", json=corpo, headers=cabecalho)


async def _controle(cliente, cabecalho) -> dict | None:
    controles = (await cliente.get("/v2/recebidos/controle", headers=cabecalho)).json()["controles"]
    assert len(controles) <= 1
    return controles[0] if controles else None


async def _nsus_gravados() -> list[str]:
    async with obter_sessionmaker()() as sessao:
        resultado = await sessao.execute(
            select(DistribuicaoDfeDocumento.nsu).order_by(DistribuicaoDfeDocumento.nsu)
        )
        return list(resultado.scalars())


async def _linhas_recebidas() -> int:
    async with obter_sessionmaker()() as sessao:
        return await sessao.scalar(select(func.count()).select_from(DocumentoRecebido)) or 0


def _n(*numeros: int) -> list[str]:
    return [f"{numero:015d}" for numero in numeros]


class TestNsuContinuo:
    async def test_cada_distnsu_parte_do_ultnsu_gravado_e_nunca_volta(
        self, cliente, app_teste, destinatario, relogio
    ) -> None:
        base = {numero: res_nfe(chave(numero)) for numero in range(1, 6)}
        an = _AmbienteNacional(base, por_lote=2)
        _ligar(app_teste, an, relogio)
        cab = destinatario["cabecalho"]

        for esperado in (2, 4):
            resposta = await _sincronizar(cliente, cab)
            assert resposta.status_code == 200, resposta.text
            assert resposta.json()["ultimo_nsu"] == f"{esperado:015d}"
            assert resposta.json()["deve_continuar"] is True
            assert (await _controle(cliente, cab))["ultimo_nsu"] == f"{esperado:015d}"

        # O 137 do Exemplo 2 da NT (ultNSU zerado) é "nada novo": o controle não volta.
        an.roteiro.append(ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"))
        zerado = await _sincronizar(cliente, cab)
        assert zerado.status_code == 200, zerado.text
        assert zerado.json()["ultimo_nsu"] == f"{4:015d}"

        relogio["agora"] = AGORA + ESPERA
        ultimo = await _sincronizar(cliente, cab)
        assert ultimo.status_code == 200 and ultimo.json()["ultimo_nsu"] == f"{5:015d}"

        assert an.ult_nsu_pedidos() == _n(0, 2, 4, 4)
        assert await _nsus_gravados() == _n(1, 2, 3, 4, 5)
        assert await _linhas_recebidas() == 5


class TestRetomada:
    async def test_falha_no_meio_do_lote_nao_deixa_nada_e_o_mesmo_pedido_grava_tudo(
        self, cliente, app_teste, destinatario, relogio, monkeypatch
    ) -> None:
        base = {numero: res_nfe(chave(numero)) for numero in range(1, 5)}
        an = _AmbienteNacional(base, por_lote=4)
        _ligar(app_teste, an, relogio)
        cab = destinatario["cabecalho"]

        original = repositorio.aplicar_nota
        aplicadas: list[str] = []

        async def cai_na_terceira(*args, **kwargs):
            aplicadas.append(kwargs["nsu"])
            if len(aplicadas) == 3:
                raise RuntimeError("queda do banco no meio do lote")
            return await original(*args, **kwargs)

        monkeypatch.setattr(repositorio, "aplicar_nota", cai_na_terceira)
        with pytest.raises(RuntimeError, match="meio do lote"):
            await _sincronizar(cliente, cab)
        monkeypatch.setattr(repositorio, "aplicar_nota", original)

        assert aplicadas == _n(1, 2, 3), "a falha foi mesmo no meio: dois já tinham sido aplicados"
        assert await _nsus_gravados() == []
        assert await _linhas_recebidas() == 0
        assert await _controle(cliente, cab) is None

        retomada = await _sincronizar(cliente, cab)
        assert retomada.status_code == 200, retomada.text
        assert (retomada.json()["nsus_gravados"], retomada.json()["documentos_novos"]) == (4, 4)
        assert an.ult_nsu_pedidos() == _n(0, 0), "a retomada pede o mesmo lote"
        assert await _nsus_gravados() == _n(1, 2, 3, 4)
        assert await _linhas_recebidas() == 4
        assert (await _controle(cliente, cab))["ultimo_nsu"] == f"{4:015d}"


class TestEsperaPersistida:
    async def test_137_espera_uma_hora_sem_tocar_o_transporte(
        self, cliente, app_teste, destinatario, relogio
    ) -> None:
        an = _AmbienteNacional()
        _ligar(app_teste, an, relogio)
        cab = destinatario["cabecalho"]

        primeira = await _sincronizar(cliente, cab)
        assert primeira.status_code == 200 and primeira.json()["cstat"] == "137"
        assert primeira.json()["motivo_espera"] == "sem_documentos"

        relogio["agora"] = AGORA + timedelta(minutes=59)
        barrada = await _sincronizar(cliente, cab)
        assert barrada.status_code == 429 and barrada.json()["codigo"] == "DISTRIBUICAO_EM_ESPERA"
        assert len(an.pedidos) == 1, "dentro da espera a recusa é local"

        relogio["agora"] = AGORA + ESPERA
        assert (await _sincronizar(cliente, cab)).status_code == 200
        assert len(an.pedidos) == 2

    async def test_656_barra_distnsu_e_consnsu_e_retoma_do_ultnsu_dele(
        self, cliente, app_teste, destinatario, relogio
    ) -> None:
        base = {numero: res_nfe(chave(numero)) for numero in range(1, 4)}
        an = _AmbienteNacional(base, por_lote=2)
        _ligar(app_teste, an, relogio)
        cab = destinatario["cabecalho"]
        assert (await _sincronizar(cliente, cab)).json()["ultimo_nsu"] == f"{2:015d}"

        an.roteiro.append(ret_dist("656", ult=9, maximo=9, motivo="Rejeicao: Consumo Indevido"))
        indevido = await _sincronizar(cliente, cab)
        assert indevido.status_code == 200, indevido.text
        corpo = indevido.json()
        assert corpo["motivo_espera"] == "consumo_indevido"
        # NT 2014.002 §3.11.4.1, p. 15: o ultNSU do 656 é o ponto de retomada; o que ficou para trás é registrado.
        assert (corpo["ultimo_nsu"], corpo["ultimo_nsu_do_an"]) == (f"{9:015d}", f"{9:015d}")
        (pulado,) = corpo["intervalos_pulados"]
        assert (pulado["de"], pulado["ate"]) == (f"{3:015d}", f"{9:015d}")
        assert "consNSU" in pulado["orientacao"]

        relogio["agora"] = AGORA + timedelta(minutes=30)
        for pedido in ({}, {"nsu": "1"}):
            barrada = await _sincronizar(cliente, cab, **pedido)
            assert barrada.status_code == 429, barrada.text
            assert barrada.json()["motivo_espera"] == "consumo_indevido"
        assert len(an.pedidos) == 2

        relogio["agora"] = AGORA + ESPERA
        depois = await _sincronizar(cliente, cab)
        assert depois.status_code == 200 and depois.json()["ultimo_nsu"] == f"{9:015d}"
        assert an.ult_nsu_pedidos() == _n(0, 2, 9)
        controle = await _controle(cliente, cab)
        assert controle["completo"] is False, "com intervalo pulado a lista não está completa"


class TestDoisWorkers:
    async def test_duas_instancias_ao_mesmo_tempo_nao_duplicam_nem_regridem(
        self, app_teste, destinatario, relogio, monkeypatch
    ) -> None:
        from app.main import criar_app
        from app.recebidos import uso_do_an

        esperando = asyncio.Event()
        original = uso_do_an._aguardar

        async def aguardar() -> None:
            esperando.set()
            await original()

        monkeypatch.setattr(uso_do_an, "_aguardar", aguardar)
        base = {numero: res_nfe(chave(numero)) for numero in range(1, 5)}
        an = _AmbienteNacional(base, por_lote=2)
        an.segurar = asyncio.Event()
        segurar = an.segurar
        cab = destinatario["cabecalho"]

        outro_worker = criar_app()
        for app in (app_teste, outro_worker):
            _ligar(app, an, relogio)
        async with (
            AsyncClient(transport=ASGITransport(app=app_teste), base_url="http://a") as um,
            AsyncClient(transport=ASGITransport(app=outro_worker), base_url="http://b") as dois,
        ):
            primeira = asyncio.create_task(_sincronizar(um, cab))
            await ate(an.na_rede, primeira)  # a primeira está "na rede", com a vez
            segunda = asyncio.create_task(_sincronizar(dois, cab))
            await ate(esperando, segunda)  # a segunda pediu a vez e a encontrou ocupada
            assert an.ult_nsu_pedidos() == _n(0), (
                "a segunda não saiu enquanto a primeira não gravou"
            )
            segurar.set()
            respostas = await asyncio.gather(primeira, segunda)

        assert [r.status_code for r in respostas] == [200, 200], [r.text for r in respostas]
        assert an.ult_nsu_pedidos() == _n(0, 2), "a segunda partiu do que a primeira gravou"
        assert sorted(r.json()["ultimo_nsu"] for r in respostas) == _n(2, 4)
        assert await _nsus_gravados() == _n(1, 2, 3, 4)
        assert await _linhas_recebidas() == 4


class TestManifestacao:
    async def test_chave_com_letra_e_recusada_antes_da_rede(
        self, cliente, app_teste, destinatario, relogio
    ) -> None:
        """O XSD do evento de manifestação ainda só aceita chave numérica: 422 com o código próprio, nada sai."""
        nota = chave(1, cnpj="12ABC34501DE35")
        an = _AmbienteNacional({1: res_nfe(nota)}, por_lote=1)
        _ligar(app_teste, an, relogio)
        cab = destinatario["cabecalho"]
        assert (await _sincronizar(cliente, cab)).status_code == 200
        pedidos = len(an.pedidos)

        resposta = await cliente.post(
            f"/v2/recebidos/{nota}/manifestacao", json={"tipo": "ciencia"}, headers=cab
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CNPJ_ALFANUMERICO_NAO_ACEITO"
        assert len(an.pedidos) == pedidos

    @pytest.mark.parametrize(
        ("tipo", "codigo", "justificativa"),
        [
            ("ciencia", "210210", None),
            ("confirmacao", "210200", None),
            ("desconhecimento", "210220", JUSTIFICATIVA),
            ("nao_realizada", "210240", JUSTIFICATIVA),
        ],
    )
    async def test_evento_sai_no_xsd_assinado_pelo_tenant_e_fica_gravado(
        self, cliente, app_teste, destinatario, relogio, tipo, codigo, justificativa
    ) -> None:
        an = _AmbienteNacional({1: res_nfe(chave(1))}, por_lote=1)
        _ligar(app_teste, an, relogio)
        cab = destinatario["cabecalho"]
        assert (await _sincronizar(cliente, cab)).status_code == 200

        an.eventos.append(ret_env_evento(chave(1), tipo=codigo))
        corpo = {"tipo": tipo} | ({"justificativa": justificativa} if justificativa else {})
        resposta = await cliente.post(
            f"/v2/recebidos/{chave(1)}/manifestacao", json=corpo, headers=cab
        )
        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["tipo_evento"], resposta.json()["protocolo"]) == (
            codigo,
            "891260000000001",
        )

        url, enviado = an.pedidos[-1]
        assert url == URL_EVENTO_HOMOLOGACAO
        env_evento = etree.fromstring(enviado).find(f".//{{{NS}}}envEvento")
        assert env_evento is not None
        # O lote como documento próprio, sem as declarações do envelope SOAP, que não fazem parte do que foi assinado.
        xml = etree.tostring(deepcopy(env_evento))
        assert erros_xsd(xml, "nfe-manifestacao-1.00/envConfRecebto_v1.00.xsd") == []
        assert env_evento.findtext(f".//{{{NS}}}tpEvento") == codigo
        assert env_evento.findtext(f".//{{{NS}}}xJust") == justificativa

        alvo = verificar_assinatura(xml, destinatario["cert_der"])
        assert etree.QName(alvo).localname == "infEvento"
        with pytest.raises(AssinaturaInvalida, match="DigestValue"):
            verificar_assinatura(adulterar_um_byte(xml, b"<chNFe>"), destinatario["cert_der"])
        outro_der = certificado_der(gerar_pfx(), SENHA.decode())
        with pytest.raises(AssinaturaInvalida):
            verificar_assinatura(xml, outro_der)

        # Relido depois de descartar o pool: só o banco sobrevive.
        await dispose_engine()
        async with obter_sessionmaker()() as sessao:
            gravado = await sessao.scalar(
                select(NfeManifestacao).where(NfeManifestacao.chave == chave(1))
            )
            linha = await sessao.scalar(
                select(DocumentoRecebido).where(DocumentoRecebido.chave == chave(1))
            )
        assert gravado is not None and linha is not None
        assert (gravado.tipo_evento, gravado.cstat, gravado.protocolo) == (
            codigo,
            "135",
            "891260000000001",
        )
        assert linha.manifestacao == tipo

    async def test_outro_tenant_nao_manifesta_a_nota_alheia(
        self, cliente, app_teste, destinatario, relogio
    ) -> None:
        an = _AmbienteNacional({1: res_nfe(chave(1))}, por_lote=1)
        _ligar(app_teste, an, relogio)
        assert (await _sincronizar(cliente, destinatario["cabecalho"])).status_code == 200

        outro = await tenant_com_escopo(cliente)
        alheia = await cliente.post(
            f"/v2/recebidos/{chave(1)}/manifestacao",
            json={"tipo": "ciencia"},
            headers=outro["cabecalho"],
        )
        assert alheia.status_code == 404, alheia.text
        assert [url for url, _ in an.pedidos].count(URL_EVENTO_HOMOLOGACAO) == 0
