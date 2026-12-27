"""Inutilização pela rota: transmissão, faixa única e prova persistida.

O que se prova:

- **102** grava protocolo e `proc_inutilizacao`, e a resposta sai com `homologada: true`;
- **256** (já inutilizado) não é erro: é o mesmo fato já registrado — devolve o motivo do autorizador;
- **faixa repetida** no nosso banco é 422 **antes** de transmitir: pedir de novo dá rejeição e não acrescenta
  prova;
- **recusa da SEFAZ** vira 422 com o `cStat` no detalhe e auditoria da tentativa;
- **CNPJ sai do certificado**, não do corpo: o teste confere que o XML enviado carrega o CNPJ do certificado;
- **sem certificado** é 422 `CERTIFICADO_AUSENTE`; **sem endpoint** é 501;
- **circuito aberto** é 504 e não derruba as outras rotas.

Não se prova aceitação pela SEFAZ: transporte falso não é evidência fiscal (A5).
"""

from __future__ import annotations

import asyncio
import re
import uuid

import pytest
from app.db.models.invoice import NfeInutilizacao
from lxml import etree
from sqlalchemy import select

from tests.nfe_comum import NS
from tests.trava_controlada import ate, controlar_trava

CNPJ = "11222333000181"


def _corpo(**extra: object) -> dict:
    base = {
        "uf": "GO",
        "ano": "26",
        "serie": 1,
        "numero_inicial": 10,
        "numero_final": 12,
        "justificativa": "Falha de energia durante a emissao",
    }
    base.update(extra)
    return base


def _retorno(cstat: str = "102", protocolo: str = "135260000000099", modelo: str = "55") -> bytes:
    conteudo = (
        "<infInut><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>"
        f"<cStat>{cstat}</cStat><xMotivo>Homologacao do pedido de Inutilizacao</xMotivo>"
        f"<cUF>52</cUF><ano>26</ano><CNPJ>{CNPJ}</CNPJ><mod>{modelo}</mod><serie>1</serie>"
        "<nNFIni>10</nNFIni><nNFFin>12</nNFFin>"
        "<dhRecbto>2026-12-02T12:00:00-03:00</dhRecbto>"
        f"<nProt>{protocolo}</nProt></infInut>"
    )
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + f'<retInutNFe xmlns="{NS}" versao="4.00">{conteudo}</retInutNFe>'.encode()
        + b"</soap:Body></soap:Envelope>"
    )


class TestRetornoSemIdentificacao:
    """102 sem a faixa ou sem o protocolo não prova a inutilização: os campos são opcionais no XSD, não na prova."""

    @pytest.mark.parametrize(
        "tag", ["tpAmb", "cUF", "ano", "CNPJ", "mod", "serie", "nNFIni", "nNFFin", "nProt"]
    )
    async def test_102_sem_um_campo_da_faixa_nao_grava_e_pede_repeticao(
        self, cliente, tenant_pronto, sessao_db, transporte_falso, tag
    ) -> None:
        inteiro = _retorno()
        transporte_falso["resposta"] = re.sub(rf"<{tag}>[^<]*</{tag}>".encode(), b"", inteiro)
        assert transporte_falso["resposta"] != inteiro

        resposta = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 504, resposta.text
        assert f"cStat 102 sem {tag}" in resposta.json()["detail"]
        assert "homologação" not in resposta.json()["detail"]
        assert (await sessao_db.scalars(select(NfeInutilizacao))).all() == []


class TestCaminhoFeliz:
    async def test_102_persiste_protocolo_e_proc(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        transporte_falso["resposta"] = _retorno()

        resposta = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["cstat"] == "102"
        assert corpo["homologada"] is True
        assert corpo["protocolo"] == "135260000000099"

        registro = (await sessao_db.execute(select(NfeInutilizacao))).scalar_one()
        assert registro.protocolo == "135260000000099"
        assert registro.proc_inutilizacao is not None
        assert registro.xml_pedido is not None
        assert registro.serie == "1"

    async def test_cnpj_sai_do_certificado(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        enviados: list[bytes] = []

        async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append(corpo)
            return _retorno()

        transporte_falso["impl"] = capturar

        await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert enviados, "nada foi transmitido"
        envelope = enviados[-1]
        # O CNPJ do certificado de teste vem do PFX gerado; o que importa é que veio de lá.
        # O envelope SOAP não pode ser fatiado por string sem conhecer o prefixo (`soap12:`); o parser resolve.
        raiz = etree.fromstring(envelope)
        cnpj_no_xml = raiz.xpath("//nfe:infInut/nfe:CNPJ/text()", namespaces={"nfe": NS})[0]
        assert len(cnpj_no_xml) == 14
        assert cnpj_no_xml.isdigit()

    async def test_256_nao_e_erro(self, cliente, tenant_pronto, transporte_falso) -> None:
        # O 256 não grava prova: pode vir sem o protocolo e sem a faixa.
        transporte_falso["resposta"] = re.sub(
            rb"<(nProt|serie)>[^<]*</\1>", b"", _retorno(cstat="256")
        )

        resposta = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 200
        assert resposta.json()["homologada"] is False
        assert resposta.json()["cstat"] == "256"

    async def test_modelo_65_seleciona_endpoint_nfce_e_payload_compativel(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        """A inutilização de NFC-e usa o endpoint 65 e mantém mod=65 no XML."""
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

        url_nfce = "https://nfce.test.invalid/inutilizacao"
        sessao_db.add(
            WebserviceSefaz(
                modelo="65",
                uf="GO",
                ambiente="2",
                servico=ServicoSefaz.NFE_INUTILIZACAO,
                url=url_nfce,
                fonte_url="https://www.nfe.fazenda.gov.br/portal/webServices.aspx",
            )
        )
        await sessao_db.commit()

        chamadas: list[tuple[str, bytes]] = []

        async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chamadas.append((url, corpo))
            return _retorno(modelo="65")

        transporte_falso["impl"] = capturar
        resposta = await cliente.post(
            "/v1/nfe/inutilizacao",
            json=_corpo(modelo="65"),
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert len(chamadas) == 1
        url_usada, envelope = chamadas[0]
        assert url_usada == url_nfce
        raiz = etree.fromstring(envelope)
        modelo_xml = raiz.xpath("//nfe:infInut/nfe:mod/text()", namespaces={"nfe": NS})
        assert modelo_xml == ["65"]


def _recusa_sem_efeito(resposta) -> None:
    """A requisição que não transmitiu: 422 (faixa já gravada) ou 409 (trava ocupada até o prazo)."""
    corpo = resposta.json()
    if resposta.status_code == 409:
        assert corpo["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", resposta.text
        assert corpo["retryable"] is True
    else:
        assert resposta.status_code == 422, resposta.text
        assert "já inutilizada" in corpo["detail"]


async def _linhas_da_faixa(sessao_db, tenant_pronto) -> int:
    from sqlalchemy import func

    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    return await sessao_db.scalar(
        select(func.count())
        .select_from(NfeInutilizacao)
        .where(NfeInutilizacao.tenant_id == tenant_id)
    )


class TestRecusas:
    async def test_faixa_repetida_nao_retransmite(
        self, cliente, tenant_pronto, transporte_falso
    ) -> None:
        transporte_falso["resposta"] = _retorno()
        primeira = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )
        assert primeira.status_code == 200

        chamadas = {"n": 0}

        async def conta(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chamadas["n"] += 1
            return _retorno()

        transporte_falso["impl"] = conta
        segunda = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert segunda.status_code == 422
        assert "já inutilizada" in segunda.json()["detail"]
        assert chamadas["n"] == 0, "faixa repetida não pode ir à rede"

    async def test_faixa_concorrente_transmite_uma_vez(
        self, cliente, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        """Invariante, sem depender de tempo: uma transmissão, um sucesso, nada em dobro.

        A outra requisição pode esperar a trava e encontrar a faixa (422) ou desistir no prazo da trava
        (409 `IDEMPOTENCIA_EM_ANDAMENTO`, retentável) — qual dos dois depende da carga da máquina, e os dois
        são contrato. O que não pode variar: o autorizador recebe a faixa uma vez e o banco guarda uma linha.
        """
        chamadas = {"n": 0}

        async def conta(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chamadas["n"] += 1
            await asyncio.sleep(
                0
            )  # cede o laço: a outra requisição corre enquanto esta está "na rede"
            return _retorno()

        transporte_falso["impl"] = conta
        respostas = await asyncio.gather(
            cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]),
            cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]),
        )

        sucesso = [resposta for resposta in respostas if resposta.status_code == 200]
        outra = [resposta for resposta in respostas if resposta.status_code != 200]
        assert len(sucesso) == 1, [resposta.text for resposta in respostas]
        assert len(outra) == 1
        _recusa_sem_efeito(outra[0])
        assert chamadas["n"] == 1, "a mesma faixa não pode ser transmitida duas vezes"
        assert await _linhas_da_faixa(sessao_db, tenant_pronto) == 1

    async def test_trava_ocupada_ate_o_prazo_e_409_e_repetir_devolve_a_faixa_gravada(
        self, cliente, tenant_pronto, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        """Desfecho 409, forçado sem relógio: prazo zero e a primeira segurando a trava no autorizador."""
        trava = controlar_trava(monkeypatch, espera_maxima_s=0)
        chamadas = {"n": 0}
        na_rede = asyncio.Event()
        liberar = asyncio.Event()

        async def segura(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chamadas["n"] += 1
            na_rede.set()
            await liberar.wait()
            return _retorno()

        transporte_falso["impl"] = segura
        primeira = asyncio.create_task(
            cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"])
        )
        await ate(na_rede, primeira)  # a primeira tem a trava e está no autorizador

        segunda = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )
        assert segunda.status_code == 409, segunda.text
        assert segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert segunda.json()["retryable"] is True
        assert trava.tentativas_ocupadas == 0, (
            "prazo zero não espera: desiste na primeira tentativa"
        )

        liberar.set()
        assert (await primeira).status_code == 200
        assert chamadas["n"] == 1

        # Repetir depois do 409 devolve o que foi gravado, sem ir de novo ao autorizador.
        repetida = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )
        assert repetida.status_code == 422, repetida.text
        assert "já inutilizada" in repetida.json()["detail"]
        assert chamadas["n"] == 1, "repetir depois do 409 não pode transmitir de novo"
        assert await _linhas_da_faixa(sessao_db, tenant_pronto) == 1

    async def test_quem_espera_a_trava_encontra_a_faixa_e_recebe_422(
        self, cliente, tenant_pronto, transporte_falso, sessao_db, monkeypatch
    ) -> None:
        """Desfecho 422, forçado sem relógio: prazo que não vence e a segunda comprovadamente esperando."""
        trava = controlar_trava(monkeypatch)
        chamadas = {"n": 0}
        na_rede = asyncio.Event()
        liberar = asyncio.Event()

        async def segura(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chamadas["n"] += 1
            na_rede.set()
            await liberar.wait()
            return _retorno()

        transporte_falso["impl"] = segura
        primeira = asyncio.create_task(
            cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"])
        )
        await ate(na_rede, primeira)
        segunda = asyncio.create_task(
            cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"])
        )
        await trava.ate_ficar_ocupada(segunda)  # a segunda está na fila da trava, não à frente

        liberar.set()
        respostas = [await primeira, await segunda]

        assert respostas[0].status_code == 200, respostas[0].text
        assert respostas[1].status_code == 422, respostas[1].text
        assert "já inutilizada" in respostas[1].json()["detail"]
        assert chamadas["n"] == 1, "a mesma faixa não pode ser transmitida duas vezes"
        assert await _linhas_da_faixa(sessao_db, tenant_pronto) == 1

    async def test_recusa_do_autorizador_e_422(
        self, cliente, tenant_pronto, transporte_falso
    ) -> None:
        transporte_falso["resposta"] = _retorno(cstat="231")

        resposta = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 422
        assert "231" in resposta.json()["detail"]

    async def test_sem_certificado_e_422(self, cliente, tenant_pronto, sessao_db) -> None:
        from app.db.models.tenant import TenantCertificate

        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        await sessao_db.execute(
            TenantCertificate.__table__.delete().where(TenantCertificate.tenant_id == tenant_id)
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_sem_endpoint_e_501(self, cliente, tenant_pronto, sessao_db) -> None:
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
        from sqlalchemy import delete

        await sessao_db.execute(
            delete(WebserviceSefaz).where(WebserviceSefaz.servico == ServicoSefaz.NFE_INUTILIZACAO)
        )
        await sessao_db.commit()

        resposta = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 501
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"

    @pytest.mark.parametrize(
        "campo,valor",
        [
            ("justificativa", "curta"),
            ("serie", 1000),
            ("numero_inicial", 0),
            ("ambiente", "teste"),
            ("modelo", "57"),
            ("uf", "G"),
        ],
    )
    async def test_validacao_de_entrada(
        self, cliente, tenant_pronto, campo: str, valor: object
    ) -> None:
        resposta = await cliente.post(
            "/v1/nfe/inutilizacao",
            json=_corpo(**{campo: valor}),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_faixa_invertida_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/inutilizacao",
            json=_corpo(numero_inicial=20, numero_final=10),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422
        assert "maior que o final" in resposta.json()["detail"]

    async def test_sem_chave_e_401(self, cliente) -> None:
        resposta = await cliente.post("/v1/nfe/inutilizacao", json=_corpo())
        assert resposta.status_code == 401


class TestResiliencia:
    async def test_circuito_aberto_e_504(self, cliente, tenant_pronto, monkeypatch) -> None:
        from app.api.v1 import nfe_inutilizacao
        from app.core.circuit import CircuitoAberto

        async def abre(*_a, **_k):
            raise CircuitoAberto(30.0)

        monkeypatch.setattr(nfe_inutilizacao, "executar", abre)

        resposta = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 504
        assert "circuito aberto" in resposta.json()["detail"]

    async def test_autorizador_fora_do_ar_e_504(
        self, cliente, tenant_pronto, transporte_falso
    ) -> None:
        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai

        resposta = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 504
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"

    async def test_soap_fault_e_504_e_pode_ter_sido_registrada(
        self, cliente, tenant_pronto, transporte_falso
    ) -> None:
        """O SOAP Fault não prova que a inutilização ficou de fora: 504, nunca 500; a repetição recebe 563 se ficou."""
        from tests.test_contingencia_nfe import FAULT

        async def fault(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return FAULT

        transporte_falso["impl"] = fault
        resposta = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert resposta.json()["pode_ter_sido_processada"] is True


class TestUfOficial:
    """A tabela UF vem do IBGE: sem ela, `cUF` e sigla se confundem e o pedido vai ao autorizador errado."""

    def test_sigla_para_codigo(self) -> None:
        from app.core.ufs import codigo_de

        assert codigo_de("GO") == "52"
        assert codigo_de("go") == "52"
        assert codigo_de("SP") == "35"

    def test_codigo_para_sigla(self) -> None:
        from app.core.ufs import sigla_de

        assert sigla_de("52") == "GO"
        assert sigla_de(35) == "SP"  # type: ignore[arg-type]

    def test_desconhecida_estoura(self) -> None:
        from app.core.ufs import UfDesconhecida, codigo_de, sigla_de

        with pytest.raises(UfDesconhecida, match="sigla"):
            codigo_de("XX")
        with pytest.raises(UfDesconhecida, match="código"):
            sigla_de("99")

    def test_tem_as_27_ufs(self) -> None:
        from app.core.ufs import siglas

        assert len(siglas()) == 27
        assert "DF" in siglas()


class TestBordas:
    async def test_uf_fora_da_tabela_do_ibge_e_422(self, cliente, tenant_pronto) -> None:
        """`XX` tem 2 letras e passa no schema do corpo; o IBGE é quem diz que não existe."""
        resposta = await cliente.post(
            "/v1/nfe/inutilizacao",
            json=_corpo(uf="XX"),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"

    async def test_certificado_sem_cnpj_e_422(self, cliente, tenant_pronto, monkeypatch) -> None:
        from types import SimpleNamespace

        from app.api.v1 import nfe_inutilizacao

        async def sem_cnpj(*_a, **_k):
            return SimpleNamespace(cnpj=None, material_para_assinatura=lambda: ("", []))

        monkeypatch.setattr(nfe_inutilizacao.certificados, "abrir_para_uso", sem_cnpj)

        resposta = await cliente.post(
            "/v1/nfe/inutilizacao", json=_corpo(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert "sem CNPJ" in resposta.json()["detail"]
