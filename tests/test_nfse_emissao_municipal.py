"""Rota municipal ABRASF 2.04 ligada à emissão, de ponta a ponta pela API (`POST /v1/emissoes` e vizinhas).

Contra Postgres real e o app inteiro; a única coisa trocada é o transporte do webservice municipal
(`obter_transporte_municipal`), que devolve retornos sintéticos no leiaute oficial. O transporte real
(mTLS com o A1 do tenant) tem prova própria em `tests/test_abrasf204_transporte_tenant.py`.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from app.api.v1 import emissoes
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import TenantFiscalConfig
from app.nfse.abrasf204.driver import ErroTransporteAbrasf
from app.nfse.abrasf204.esquema import NS_NFSE
from app.nfse.abrasf204.soap import Operacao
from app.nfse.adapter import SefinMockAdapter
from sqlalchemy import select, update

from tests.apoio_abrasf204 import CNPJ_PRESTADOR, IBGE_FICTICIO, URL_FICTICIA, lista_alertas
from tests.apoio_emissao_municipal import (
    CHAVE,
    EXTRA_MUNICIPAL,
    NUMERO_NFSE,
    SERIE,
    TransporteMunicipal,
    cabecalho,
    cancelamento_ok,
    cancelamento_recusado,
    configurar_municipal,
    consulta_ok,
    consulta_sem_nota,
    criar_tenant,
    dados_do_envio,
    emitir,
    enviar_certificado,
    gerar_ok,
    gerar_recusado,
    registrar_municipio,
    remover_municipio,
    sondar_travas,
    travada,
)
from tests.test_emissoes_ramos import habilitar_producao_nfse
from tests.test_fase2_certificado import SENHA, gerar_pfx

N = f"{{{NS_NFSE}}}"


@pytest.fixture
def transporte(app_teste):
    duble = TransporteMunicipal(
        GerarNfse=gerar_ok(),
        ConsultarNfsePorRps=consulta_sem_nota(),
        CancelarNfse=cancelamento_ok(),
    )
    app_teste.dependency_overrides[emissoes.obter_transporte_municipal] = lambda: duble
    yield duble
    app_teste.dependency_overrides.pop(emissoes.obter_transporte_municipal, None)


@pytest.fixture
def sem_nacional(monkeypatch):
    """A rota municipal não pode cair no dublê nacional (`NFSE_ADAPTER=mock` no ambiente de teste)."""

    def proibido(self, *_args, **_kwargs):
        raise AssertionError("a rota municipal chamou o emissor nacional")

    for metodo in ("emitir", "consultar_dps", "consultar_nfse", "registrar_evento"):
        monkeypatch.setattr(SefinMockAdapter, metodo, proibido)


@pytest.fixture
async def prestador(cliente, sessao_db, sem_nacional):
    tenant = await criar_tenant(cliente)
    await configurar_municipal(cliente, sessao_db, tenant)
    await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)
    await registrar_municipio(sessao_db)
    return tenant


async def _fatura(sessao, invoice_id: str) -> Invoice:
    sessao.expire_all()
    return (
        await sessao.execute(select(Invoice).where(Invoice.id == uuid.UUID(invoice_id)))
    ).scalar_one()


async def _documento(sessao, invoice_id: str) -> FiscalDocument:
    sessao.expire_all()
    return (
        await sessao.execute(
            select(FiscalDocument).where(FiscalDocument.invoice_id == uuid.UUID(invoice_id))
        )
    ).scalar_one()


async def _eventos(sessao, invoice_id: str) -> list[InvoiceEvent]:
    sessao.expire_all()
    return list(
        (
            await sessao.execute(
                select(InvoiceEvent)
                .where(InvoiceEvent.invoice_id == uuid.UUID(invoice_id))
                .order_by(InvoiceEvent.created_at)
            )
        ).scalars()
    )


async def _config(sessao, tenant) -> TenantFiscalConfig:
    sessao.expire_all()
    return (
        await sessao.execute(
            select(TenantFiscalConfig).where(
                TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"])
            )
        )
    ).scalar_one()


class TestEmissao:
    async def test_rota_municipal_nao_depende_da_versao_nacional(
        self, cliente, prestador, transporte, monkeypatch
    ) -> None:
        """A escolha do leiaute nacional (ADR 0017) só roda na rota nacional: falhar nela não trava a ABRASF."""
        from app.nfse import servico

        def falha(*_a, **_k):
            raise ValueError("versão nacional indisponível")

        monkeypatch.setattr(servico, "versao_para_emissao", falha)
        resposta = await emitir(cliente, prestador, "municipal-sem-versao-nacional")
        assert resposta.status_code == 201, resposta.text
        assert transporte.operacoes() == ["GerarNfse"]

    async def test_nota_municipal_nao_carrega_versao_do_leiaute_nacional(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        """Nenhum registro da nota ABRASF leva `versao_leiaute`/`leiaute` (ADR 0017 é só da rota nacional)."""
        resposta = await emitir(cliente, prestador, "municipal-sem-leiaute-nacional")
        assert resposta.status_code == 201, resposta.text
        invoice_id = resposta.json()["invoice_id"]
        for evento in await _eventos(sessao_db, invoice_id):
            for bloco in (evento.requisicao or {}, evento.resposta or {}):
                assert "versao_leiaute" not in bloco and "leiaute" not in bloco, evento.tipo
        documento = await _documento(sessao_db, invoice_id)
        assert "versao_leiaute" not in (documento.resposta_bruta or {})

    async def test_emite_pelo_municipio_e_persiste_a_nfse(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        resposta = await emitir(
            cliente,
            prestador,
            "municipal-0001",
            tomador_documento="123.456.789-09",
            tomador_nome="Cliente Fictício",
            tomador_email="cliente@example.com",
        )

        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["status"] == StatusFatura.AUTORIZADA.value
        assert corpo["chave"] == CHAVE
        assert transporte.operacoes() == ["GerarNfse"]
        envio = transporte.envios[0]
        assert envio["url"] == URL_FICTICIA
        assert envio["acao_soap"] == "http://nfse.abrasf.org.br/GerarNfse"
        assert envio["versao_soap"] == "1.1"
        assert envio["credencial"] is None

        dados = dados_do_envio(envio["corpo"], Operacao.GERAR_NFSE)
        inf = dados.find(f"{N}Rps/{N}InfDeclaracaoPrestacaoServico")
        assert inf.findtext(f"{N}Rps/{N}IdentificacaoRps/{N}Numero") == "1"
        assert inf.findtext(f"{N}Rps/{N}IdentificacaoRps/{N}Serie") == SERIE
        assert inf.findtext(f"{N}Servico/{N}ItemListaServico") == "01.07"
        assert inf.findtext(f"{N}Servico/{N}CodigoMunicipio") == IBGE_FICTICIO
        assert inf.findtext(f"{N}Servico/{N}Valores/{N}ValorServicos") == "1500.00"
        assert inf.findtext(f"{N}Prestador/{N}CpfCnpj/{N}Cnpj") == CNPJ_PRESTADOR
        assert inf.findtext(f"{N}Prestador/{N}InscricaoMunicipal") == "12345"
        assert inf.findtext(f"{N}TomadorServico/{N}IdentificacaoTomador/{N}CpfCnpj/{N}Cpf") == (
            "12345678909"
        )
        assert inf.findtext(f"{N}TomadorServico/{N}Contato/{N}Email") == "cliente@example.com"
        assert inf.findtext(f"{N}OptanteSimplesNacional") == "2"
        assert inf.findtext(f"{N}IncentivoFiscal") == "2"
        assert dados.find(f"{N}Rps/{{http://www.w3.org/2000/09/xmldsig#}}Signature") is not None

        documento = await _documento(sessao_db, corpo["invoice_id"])
        assert documento.chave == CHAVE
        assert documento.numero == NUMERO_NFSE
        assert documento.serie == SERIE
        assert documento.resposta_bruta["rota"] == "abrasf_2_04"
        assert documento.resposta_bruta["codigo_verificacao"] == "AB12CD34"
        assert documento.resposta_bruta["rps"] == {"numero": 1, "serie": SERIE, "tipo": 1}
        assert "<CompNfse" in documento.xml_autorizado
        assert "GerarNfseEnvio" in documento.xml_assinado
        tipos = [evento.tipo for evento in await _eventos(sessao_db, corpo["invoice_id"])]
        assert tipos == ["envio_iniciado", "autorizada"]
        assert (await _config(sessao_db, prestador)).proximo_numero_dps == 2

        detalhe = await cliente.get(
            f"/v1/emissoes/{corpo['invoice_id']}", headers=cabecalho(prestador)
        )
        assert detalhe.status_code == 200
        assert NUMERO_NFSE in detalhe.json()["xml_autorizado"]

    async def test_alerta_do_municipio_fica_registrado(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["GerarNfse"] = [gerar_ok(alerta=lista_alertas("A01"))]
        resposta = await emitir(cliente, prestador, "municipal-alerta")
        assert resposta.status_code == 201, resposta.text
        documento = await _documento(sessao_db, resposta.json()["invoice_id"])
        assert documento.resposta_bruta["alertas"] == [{"codigo": "A01", "mensagem": "Alerta A01"}]

    async def test_reenvio_idempotente_nao_transmite_de_novo(
        self, cliente, prestador, transporte
    ) -> None:
        primeira = await emitir(cliente, prestador, "municipal-idem")
        segunda = await emitir(cliente, prestador, "municipal-idem")
        assert primeira.status_code == 201, primeira.text
        assert segunda.status_code == 200
        assert segunda.json()["ja_existia"] is True
        assert segunda.json()["chave"] == CHAVE
        assert transporte.operacoes() == ["GerarNfse"]

    async def test_numero_do_rps_e_monotonico(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["GerarNfse"] = [
            gerar_ok("2026000001", rps=1),
            gerar_ok("2026000002", rps=2),
        ]
        for chave in ("municipal-seq-1", "municipal-seq-2"):
            resposta = await emitir(cliente, prestador, chave)
            assert resposta.status_code == 201, resposta.text
        numeros = [
            dados_do_envio(envio["corpo"], Operacao.GERAR_NFSE).findtext(
                f".//{N}IdentificacaoRps/{N}Numero"
            )
            for envio in transporte.envios
        ]
        assert numeros == ["1", "2"]
        assert (await _config(sessao_db, prestador)).proximo_numero_dps == 3

    async def test_tomador_cnpj_e_desconto_e_regime(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        config = await _config(sessao_db, prestador)
        config.extra = {
            **EXTRA_MUNICIPAL,
            "c_trib_mun": "0107",
            "regime_especial_tributacao": 6,
            "incentivo_fiscal": True,
        }
        config.cnae_principal = "6209100"
        # Optante do Simples na rota municipal: ME/EPP com competência anterior a 2026-11. O MEI não serve mais de
        # exemplo: a exceção 1 da E0039 (Anexo I v1.02, linha 178) o manda sempre para o Emissor Nacional.
        config.simples_nacional = True
        # Competência de outro mês: o regime daquela data é do cadastro dizer (`regime_inicio`).
        config.regime_inicio = date(2020, 1, 1)
        await sessao_db.commit()

        resposta = await emitir(
            cliente,
            prestador,
            "municipal-cnpj",
            tomador_documento="11.222.333/0001-81",
            tomador_nome="Cliente PJ",
            competencia="2026-10",
            data_competencia="2026-10-30",
        )
        assert resposta.status_code == 201, resposta.text
        inf = dados_do_envio(transporte.envios[0]["corpo"], Operacao.GERAR_NFSE).find(
            f"{N}Rps/{N}InfDeclaracaoPrestacaoServico"
        )
        assert inf.findtext(f"{N}TomadorServico/{N}IdentificacaoTomador/{N}CpfCnpj/{N}Cnpj") == (
            "11222333000181"
        )
        assert inf.findtext(f"{N}TomadorServico/{N}RazaoSocial") == "Cliente PJ"
        assert inf.findtext(f"{N}Servico/{N}CodigoTributacaoMunicipio") == "0107"
        assert inf.findtext(f"{N}Servico/{N}CodigoCnae") == "6209100"
        assert inf.findtext(f"{N}RegimeEspecialTributacao") == "6"
        assert inf.findtext(f"{N}OptanteSimplesNacional") == "1"
        assert inf.findtext(f"{N}IncentivoFiscal") == "1"


class TestRecusaAntesDeEnviar:
    async def test_municipio_sem_registro_tem_codigo_estavel(
        self, cliente, sessao_db, sem_nacional, transporte
    ) -> None:
        tenant = await criar_tenant(cliente)
        await configurar_municipal(cliente, sessao_db, tenant, codigo="9999950")
        await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)
        await remover_municipio(sessao_db, "9999950")

        resposta = await emitir(cliente, tenant, "sem-registro-1")

        assert resposta.status_code == 422, resposta.text
        corpo = resposta.json()
        assert resposta.headers["content-type"].startswith("application/problem+json")
        assert corpo["codigo"] == "NFSE_MUNICIPIO_SEM_REGISTRO"
        assert "9999950" in corpo["detail"]
        assert "registrar o município" in corpo["pendencia"]
        assert corpo["retryable"] is False
        assert transporte.envios == []
        # Nada consumido: nem número de RPS, nem certificado, nem fatura gravada.
        assert (await _config(sessao_db, tenant)).proximo_numero_dps == 1
        usos = (await sessao_db.execute(select(CertificadoUso.operacao))).scalars().all()
        assert "emissao" not in usos
        assert (await sessao_db.execute(select(Invoice))).scalars().all() == []

        # Depois de registrar o município, a mesma chave emite (a recusa não gravou a fatura).
        await registrar_municipio(sessao_db, "9999950")
        de_novo = await emitir(cliente, tenant, "sem-registro-1")
        assert de_novo.status_code == 201, de_novo.text

    async def test_recusa_do_xsd_nao_cita_o_nome_do_tomador(
        self, cliente, prestador, transporte
    ) -> None:
        nome = "Maria Ficticia " * 12  # `tsRazaoSocial` vai até 150
        resposta = await emitir(
            cliente,
            prestador,
            "municipal-xsd-0001",
            tomador_documento="12345678909",
            tomador_nome=nome.strip(),
        )
        assert resposta.status_code == 422, resposta.text
        assert "RazaoSocial" in resposta.text and "Maria" not in resposta.text
        assert transporte.envios == []

    async def test_producao_exige_municipio_homologado(
        self, cliente, sessao_db, sem_nacional, transporte
    ) -> None:
        tenant = await criar_tenant(cliente)
        await configurar_municipal(
            cliente, sessao_db, tenant, codigo="9999951", ambiente="producao"
        )
        await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)
        await registrar_municipio(sessao_db, "9999951", homologado=False)
        await habilitar_producao_nfse(sessao_db, tenant)

        resposta = await emitir(cliente, tenant, "producao-0001", ambiente="producao")

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "NFSE_MUNICIPIO_NAO_HOMOLOGADO"
        assert transporte.envios == []

    @pytest.mark.parametrize(
        ("campos", "codigo"),
        [
            ({"exige_credencial_municipal": True}, "NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO"),
            ({"url_homologacao": None}, "NFSE_REGISTRO_MUNICIPAL_INCOMPLETO"),
            ({"versao_layout": "2.03"}, "NFSE_REGISTRO_MUNICIPAL_INCOMPATIVEL"),
            ({"provedor": "ginfes"}, "NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER"),
        ],
        ids=["credencial", "incompleto", "incompativel", "provedor"],
    )
    async def test_registro_inutilizavel_recusa_com_codigo(
        self, cliente, sessao_db, sem_nacional, transporte, campos, codigo
    ) -> None:
        tenant = await criar_tenant(cliente)
        await configurar_municipal(cliente, sessao_db, tenant, codigo="9999952")
        await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)
        await registrar_municipio(sessao_db, "9999952", **campos)

        resposta = await emitir(cliente, tenant, f"registro-{codigo.lower()}"[:60])

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == codigo
        assert resposta.json()["pendencia"]
        assert transporte.envios == []

    async def test_sem_item_lista_servico(self, cliente, sessao_db, prestador, transporte) -> None:
        config = await _config(sessao_db, prestador)
        config.extra = {}
        await sessao_db.commit()
        resposta = await emitir(cliente, prestador, "sem-item-0001")
        assert resposta.status_code == 422, resposta.text
        assert "item_lista_servico" in resposta.json()["detail"]
        assert transporte.envios == []

    @pytest.mark.parametrize("exigibilidade", [1, 6, 7])
    async def test_incidencia_e_declarada_com_iss_exigivel_ou_suspenso(
        self, cliente, sessao_db, prestador, transporte, exigibilidade
    ) -> None:
        """E311 da tabela de erros ABRASF 2.04: sem `municipio_incidencia`, nada é presumido nem enviado."""
        config = await _config(sessao_db, prestador)
        extra = {**EXTRA_MUNICIPAL, "exigibilidade_iss": exigibilidade, "numero_processo": "1"}
        del extra["municipio_incidencia"]
        config.extra = extra
        await sessao_db.commit()
        resposta = await emitir(cliente, prestador, f"sem-incidencia-{exigibilidade}")
        assert resposta.status_code == 422, resposta.text
        assert "`municipio_incidencia`" in resposta.json()["detail"]
        assert transporte.envios == []

    @pytest.mark.parametrize(("exigibilidade", "incidencia"), [(1, "5208707"), (4, None)])
    async def test_incidencia_vai_ao_rps_so_como_declarada(
        self, cliente, sessao_db, prestador, transporte, exigibilidade, incidencia
    ) -> None:
        """Com o ISSQN exigível vai a declarada, não o local da prestação; fora do E311 não é pedida."""
        config = await _config(sessao_db, prestador)
        extra = {**EXTRA_MUNICIPAL, "exigibilidade_iss": exigibilidade}
        if incidencia is None:
            del extra["municipio_incidencia"]
        config.extra = extra
        await sessao_db.commit()
        resposta = await emitir(cliente, prestador, f"incidencia-{exigibilidade}")
        assert resposta.status_code == 201, resposta.text
        servico = dados_do_envio(transporte.envios[0]["corpo"], Operacao.GERAR_NFSE).find(
            f".//{N}Servico"
        )
        assert servico.findtext(f"{N}MunicipioIncidencia") == incidencia
        assert servico.findtext(f"{N}CodigoMunicipio") == IBGE_FICTICIO

    async def test_pedido_gravado_antes_da_regra_repete_sem_reenviar(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        """A repetição devolve o que foi gravado, sem montar o RPS de novo: a regra nova não quebra o pedido antigo."""
        primeira = await emitir(cliente, prestador, "gravado-antes-0001")
        assert primeira.status_code == 201, primeira.text
        config = await _config(sessao_db, prestador)
        config.extra = {k: v for k, v in EXTRA_MUNICIPAL.items() if k != "municipio_incidencia"}
        await sessao_db.commit()
        repetida = await emitir(cliente, prestador, "gravado-antes-0001")
        assert (repetida.status_code, repetida.json()["ja_existia"]) == (200, True), repetida.text
        assert repetida.json()["chave"] == primeira.json()["chave"]
        assert transporte.operacoes() == ["GerarNfse"]

    async def test_tomador_so_com_nome_vai_sem_identificacao(
        self, cliente, prestador, transporte
    ) -> None:
        resposta = await emitir(
            cliente, prestador, "tomador-nome-0001", tomador_nome="Cliente Avulso"
        )
        assert resposta.status_code == 201, resposta.text
        tomador = dados_do_envio(transporte.envios[0]["corpo"], Operacao.GERAR_NFSE).find(
            f".//{N}TomadorServico"
        )
        assert tomador.findtext(f"{N}RazaoSocial") == "Cliente Avulso"
        assert tomador.find(f"{N}IdentificacaoTomador") is None

    async def test_tomador_com_documento_que_o_rps_nao_admite(
        self, cliente, prestador, transporte
    ) -> None:
        resposta = await emitir(
            cliente, prestador, "tomador-0001", tomador_documento="123456789", tomador_nome="X"
        )
        assert resposta.status_code == 422, resposta.text
        assert "9 caracteres" in resposta.json()["detail"]
        assert transporte.envios == []

    async def test_falha_de_leiaute_recusa_antes_de_reservar_o_numero(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        config = await _config(sessao_db, prestador)
        config.extra = {**EXTRA_MUNICIPAL, "item_lista_servico": "item-longo-demais"}
        await sessao_db.commit()

        resposta = await emitir(cliente, prestador, "leiaute-0001")

        assert resposta.status_code == 422, resposta.text
        assert "leiaute ABRASF 2.04" in resposta.json()["detail"]
        assert transporte.envios == []
        assert (await _config(sessao_db, prestador)).proximo_numero_dps == 1
        fatura = (await sessao_db.execute(select(Invoice))).scalar_one()
        assert fatura.status is StatusFatura.PENDENTE

    async def test_certificado_de_outro_cnpj_sem_procuracao_no_padrao(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        config = await _config(sessao_db, prestador)
        config.cnpj_prestador = "99888777000166"
        await sessao_db.commit()

        resposta = await emitir(cliente, prestador, "procuracao-0001")

        assert resposta.status_code == 409, resposta.text
        assert "MUNICIPAL_SEM_PROCURACAO" in resposta.json()["detail"]
        assert transporte.envios == []


class TestDesfechoDoMunicipio:
    async def test_recusa_do_municipio_vira_rejeicao(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["GerarNfse"] = [gerar_recusado("E160", "E44")]

        resposta = await emitir(cliente, prestador, "recusa-0001")

        assert resposta.status_code == 502, resposta.text
        # O handler achata `detail` em texto (mesmo contrato do nacional, ver test_emissoes_ramos).
        detalhe = resposta.json()["detail"]
        assert "tipo=rejeicao" in detalhe
        assert "'codigo': 'E160'" in detalhe and "'codigo': 'E44'" in detalhe
        assert "pode_ter_sido_processada=False" in detalhe
        assert transporte.operacoes() == ["GerarNfse"]
        fatura = (await sessao_db.execute(select(Invoice))).scalar_one()
        assert fatura.status is StatusFatura.REJEITADA
        (evento,) = [e for e in await _eventos(sessao_db, str(fatura.id)) if e.tipo == "rejeitada"]
        assert evento.requisicao == {"numero_dps": 1}, "o evento diz qual número gastou"

    async def test_transporte_falhou_e_a_consulta_achou_a_nota(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["GerarNfse"] = [ErroTransporteAbrasf("timeout de leitura")]
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]

        resposta = await emitir(cliente, prestador, "ambiguo-0001")

        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["chave"] == CHAVE
        assert transporte.operacoes() == ["GerarNfse", "ConsultarNfsePorRps"]
        documento = await _documento(sessao_db, resposta.json()["invoice_id"])
        assert "GerarNfseEnvio" in documento.xml_assinado

    async def test_retorno_divergente_e_ambiguo(self, cliente, prestador, transporte) -> None:
        # O município devolve a nota de OUTRO RPS: não é sucesso, e não é recusa.
        transporte.respostas["GerarNfse"] = [gerar_ok(rps=7)]
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
        resposta = await emitir(cliente, prestador, "divergente-0001")
        assert resposta.status_code == 201, resposta.text
        assert transporte.operacoes() == ["GerarNfse", "ConsultarNfsePorRps"]

    async def test_ambiguo_sem_nota_fica_processando_e_reconcilia(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        transporte.respostas["GerarNfse"] = [ErroTransporteAbrasf("conexão caiu")]

        resposta = await emitir(cliente, prestador, "ambiguo-0002")

        assert resposta.status_code == 502, resposta.text
        assert "pode_ter_sido_processada=True" in resposta.json()["detail"]
        invoice_id = (await sessao_db.execute(select(Invoice.id))).scalar_one()
        fatura = await _fatura(sessao_db, str(invoice_id))
        assert fatura.status is StatusFatura.PROCESSANDO
        evento = (await _eventos(sessao_db, str(invoice_id)))[-1]
        assert evento.tipo == "timeout_ambiguo"
        assert evento.requisicao["rota"] == "abrasf_2_04"
        assert evento.requisicao["rps"] == {"numero": 1, "serie": SERIE, "tipo": 1}
        assert evento.requisicao["numero_dps"] == 1

        # Reconciliação ainda sem nota: continua PROCESSANDO, sem erro.
        inconclusiva = await cliente.post(
            f"/v1/emissoes/{invoice_id}/reconciliar", headers=cabecalho(prestador)
        )
        assert inconclusiva.status_code == 200, inconclusiva.text
        assert inconclusiva.json()["status"] == StatusFatura.PROCESSANDO.value

        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
        concluida = await cliente.post(
            f"/v1/emissoes/{invoice_id}/reconciliar", headers=cabecalho(prestador)
        )
        assert concluida.status_code == 200, concluida.text
        assert concluida.json()["status"] == StatusFatura.AUTORIZADA.value
        assert concluida.json()["chave"] == CHAVE
        assert transporte.operacoes() == [
            "GerarNfse",
            "ConsultarNfsePorRps",
            "ConsultarNfsePorRps",
            "ConsultarNfsePorRps",
        ]
        documento = await _documento(sessao_db, str(invoice_id))
        # A tentativa guardou o XML enviado: a nota reconciliada o leva, como a emissão direta.
        assert "GerarNfseEnvio" in documento.xml_assinado


class TestCancelamento:
    async def _autorizada(self, cliente, prestador) -> str:
        resposta = await emitir(cliente, prestador, f"cancelar-{uuid.uuid4().hex[:8]}")
        assert resposta.status_code == 201, resposta.text
        return resposta.json()["invoice_id"]

    async def _cancelar(self, cliente, prestador, invoice_id: str, c_motivo: str = "1"):
        return await cliente.post(
            f"/v1/emissoes/{invoice_id}/cancelamento",
            json={"c_motivo": c_motivo, "x_motivo": "Erro na emissão da nota de teste"},
            headers=cabecalho(prestador),
        )

    async def test_cancela_no_municipio(self, cliente, sessao_db, prestador, transporte) -> None:
        invoice_id = await self._autorizada(cliente, prestador)

        resposta = await self._cancelar(cliente, prestador, invoice_id)

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["status"] == StatusFatura.CANCELADA.value
        assert resposta.json()["data_processamento"] == "2026-12-10T15:00:00"
        assert transporte.operacoes() == ["GerarNfse", "CancelarNfse"]
        dados = dados_do_envio(transporte.envios[1]["corpo"], Operacao.CANCELAR_NFSE)
        inf = dados.find(f"{N}Pedido/{N}InfPedidoCancelamento")
        assert inf.findtext(f"{N}IdentificacaoNfse/{N}Numero") == NUMERO_NFSE
        assert inf.findtext(f"{N}IdentificacaoNfse/{N}CodigoMunicipio") == IBGE_FICTICIO
        assert inf.findtext(f"{N}CodigoCancelamento") == "1"
        assert dados.find(f"{N}Pedido/{{http://www.w3.org/2000/09/xmldsig#}}Signature") is not None
        documento = await _documento(sessao_db, invoice_id)
        assert documento.cancelado_em is not None
        evento = (await _eventos(sessao_db, invoice_id))[-1]
        assert evento.tipo == "cancelamento"
        assert evento.requisicao["rota"] == "abrasf_2_04"

    async def test_codigo_nacional_9_nao_existe_no_abrasf(
        self, cliente, prestador, transporte
    ) -> None:
        invoice_id = await self._autorizada(cliente, prestador)
        resposta = await self._cancelar(cliente, prestador, invoice_id, c_motivo="9")
        assert resposta.status_code == 422, resposta.text
        assert "tsCodigoCancelamentoNfse" in resposta.json()["detail"]
        assert transporte.operacoes() == ["GerarNfse"]

    async def test_recusa_do_municipio(self, cliente, sessao_db, prestador, transporte) -> None:
        invoice_id = await self._autorizada(cliente, prestador)
        transporte.respostas["CancelarNfse"] = [cancelamento_recusado()]

        resposta = await self._cancelar(cliente, prestador, invoice_id)

        assert resposta.status_code == 502, resposta.text
        assert "'codigo': 'E79'" in resposta.json()["detail"]
        assert (await _fatura(sessao_db, invoice_id)).status is StatusFatura.AUTORIZADA
        assert (await _eventos(sessao_db, invoice_id))[-1].tipo == "cancelamento_falhou"

    async def test_ambiguo_confirmado_pela_consulta(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        invoice_id = await self._autorizada(cliente, prestador)
        transporte.respostas["CancelarNfse"] = [ErroTransporteAbrasf("timeout")]
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(cancelada=True)]

        resposta = await self._cancelar(cliente, prestador, invoice_id)

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["status"] == StatusFatura.CANCELADA.value
        assert transporte.operacoes() == ["GerarNfse", "CancelarNfse", "ConsultarNfsePorRps"]

    @pytest.mark.parametrize("consulta", [consulta_ok(), consulta_sem_nota()], ids=["viva", "sem"])
    async def test_ambiguo_nao_confirmado(
        self, cliente, sessao_db, prestador, transporte, consulta
    ) -> None:
        invoice_id = await self._autorizada(cliente, prestador)
        transporte.respostas["CancelarNfse"] = [ErroTransporteAbrasf("timeout")]
        transporte.respostas["ConsultarNfsePorRps"] = [consulta]

        resposta = await self._cancelar(cliente, prestador, invoice_id)

        assert resposta.status_code == 502, resposta.text
        assert "pode_ter_sido_processada=True" in resposta.json()["detail"]
        assert (await _fatura(sessao_db, invoice_id)).status is StatusFatura.AUTORIZADA

    async def test_falha_local_do_pedido(self, cliente, sessao_db, prestador, transporte) -> None:
        invoice_id = await self._autorizada(cliente, prestador)
        # Número de NFS-e fora do `tsNumeroNfse` (15 dígitos): o pedido não passa no XSD e não sai.
        documento = await _documento(sessao_db, invoice_id)
        documento.resposta_bruta = {**documento.resposta_bruta, "numero_nfse": "9" * 16}
        await sessao_db.commit()

        resposta = await self._cancelar(cliente, prestador, invoice_id)

        assert resposta.status_code == 409, resposta.text
        assert transporte.operacoes() == ["GerarNfse"]

    async def test_certificado_de_outro_cnpj_nao_cancela(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        invoice_id = await self._autorizada(cliente, prestador)
        documento = await _documento(sessao_db, invoice_id)
        documento.resposta_bruta = {
            **documento.resposta_bruta,
            "prestador": {"cnpj": "99888777000166", "inscricao_municipal": None},
        }
        await sessao_db.commit()

        resposta = await self._cancelar(cliente, prestador, invoice_id)

        assert resposta.status_code == 409, resposta.text
        assert "prestador" in resposta.json()["detail"]
        assert transporte.operacoes() == ["GerarNfse"]

    async def test_sem_certificado_ativo(self, cliente, sessao_db, prestador, transporte) -> None:
        from app.db.models.tenant import TenantCertificate

        invoice_id = await self._autorizada(cliente, prestador)
        await sessao_db.execute(update(TenantCertificate).values(ativo=False))
        await sessao_db.commit()

        resposta = await self._cancelar(cliente, prestador, invoice_id)

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"


class TestOperacoesDoLeiauteNacional:
    async def test_evento_nacional_nao_se_aplica(self, cliente, prestador, transporte) -> None:
        emitida = await emitir(cliente, prestador, "evento-0001")
        resposta = await cliente.post(
            f"/v1/emissoes/{emitida.json()['invoice_id']}/eventos",
            json={"codigo": "202201", "campos": {}},
            headers=cabecalho(prestador),
        )
        assert resposta.status_code == 422, resposta.text
        assert "ABRASF" in resposta.json()["detail"]
        assert transporte.operacoes() == ["GerarNfse"]

    @pytest.mark.parametrize(
        "caminho", ["danfse", "representacao?formato=danfse"], ids=["danfse", "representacao"]
    )
    async def test_danfse_nacional_nao_representa_a_nota(
        self, cliente, prestador, transporte, caminho
    ) -> None:
        emitida = await emitir(cliente, prestador, f"danfse-{caminho[:5]}")
        resposta = await cliente.get(
            f"/v1/emissoes/{emitida.json()['invoice_id']}/{caminho}", headers=cabecalho(prestador)
        )
        assert resposta.status_code == 422, resposta.text
        assert "ABRASF" in resposta.json()["detail"]


class TestLoteEVarredor:
    async def test_lote_emite_cada_linha_pelo_municipio(
        self, cliente, sessao_db, prestador, monkeypatch
    ) -> None:
        """`/v1/lotes` usa o transporte padrão do tenant: cada linha vira um `GerarNfse`."""
        from app.nfse.abrasf204.transporte import TransporteAbrasfDoTenant

        def responder(corpo: bytes) -> bytes:
            from tests.apoio_emissao_municipal import numero_do_rps

            numero = numero_do_rps(corpo, Operacao.GERAR_NFSE)
            return gerar_ok(f"20260000{numero:02d}", rps=numero)

        duble = TransporteMunicipal(GerarNfse=responder)
        monkeypatch.setattr(
            TransporteAbrasfDoTenant, "enviar", lambda self, **kw: duble.enviar(**kw)
        )
        csv = (
            "idempotency_key,valor,descricao\n"
            "lote-municipal-01,100.00,Servico um\n"
            "lote-municipal-02,200.00,Servico dois\n"
        )
        resposta = await cliente.post(
            "/v1/lotes?processar_agora=true",
            files={"arquivo": ("lote.csv", csv.encode(), "text/csv")},
            headers=cabecalho(prestador),
        )

        assert resposta.status_code == 200, resposta.text
        relatorio = resposta.json()["relatorio"]
        assert [linha["status"] for linha in relatorio] == ["autorizado", "autorizado"]
        assert duble.operacoes() == ["GerarNfse", "GerarNfse"]
        chaves = sorted((await sessao_db.execute(select(FiscalDocument.chave))).scalars().all())
        assert chaves == [f"NFSE-{IBGE_FICTICIO}-2026000001", f"NFSE-{IBGE_FICTICIO}-2026000002"]

    async def test_varredor_reconcilia_fatura_municipal(
        self, cliente, sessao_db, prestador, transporte, monkeypatch
    ) -> None:
        from app.nfse import servico as emissao_service
        from app.nfse.abrasf204.transporte import TransporteAbrasfDoTenant

        transporte.respostas["GerarNfse"] = [ErroTransporteAbrasf("timeout")]
        resposta = await emitir(cliente, prestador, "varredor-0001")
        assert resposta.status_code == 502, resposta.text
        invoice_id = resposta_id = (await sessao_db.execute(select(Invoice.id))).scalar_one()
        await sessao_db.execute(
            update(Invoice)
            .where(Invoice.id == invoice_id)
            .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
        )
        await sessao_db.commit()

        duble = TransporteMunicipal(ConsultarNfsePorRps=consulta_ok())
        monkeypatch.setattr(
            TransporteAbrasfDoTenant, "enviar", lambda self, **kw: duble.enviar(**kw)
        )
        concluidas = await emissao_service.reconciliar_pendentes(sessao_db)

        assert concluidas == [resposta_id]
        assert duble.operacoes() == ["ConsultarNfsePorRps"]
        assert (await _fatura(sessao_db, str(invoice_id))).status is StatusFatura.AUTORIZADA


class TestIsolamentoEntreTenants:
    """BOLA: a nota municipal de A não é lida, reconciliada nem cancelada por B."""

    async def test_outro_tenant_recebe_404(self, cliente, prestador, transporte) -> None:
        emitida = await emitir(cliente, prestador, "bola-0001")
        invoice_id = emitida.json()["invoice_id"]
        intruso = await criar_tenant(cliente)

        for metodo, caminho, corpo in (
            ("get", f"/v1/emissoes/{invoice_id}", None),
            ("post", f"/v1/emissoes/{invoice_id}/reconciliar", None),
            (
                "post",
                f"/v1/emissoes/{invoice_id}/cancelamento",
                {"c_motivo": "1", "x_motivo": "Tentativa de outro tenant"},
            ),
        ):
            resposta = await getattr(cliente, metodo)(
                caminho, headers=cabecalho(intruso), **({"json": corpo} if corpo else {})
            )
            assert resposta.status_code == 404, (caminho, resposta.text)
        assert transporte.operacoes() == ["GerarNfse"]


class TestServico:
    """Ramos que a API não alcança: desconto (o contrato da rota não o recebe) e transporte padrão."""

    async def _fatura_pendente(self, sessao, tenant, **campos) -> Invoice:
        # Competência fixa: sem o início, o regime atual só vale no mês corrente.
        (await _config(sessao, tenant)).regime_inicio = date(2020, 1, 1)
        fatura = Invoice(
            tenant_id=uuid.UUID(tenant["id"]),
            idempotency_key=f"servico-{uuid.uuid4().hex[:8]}",
            status=StatusFatura.PENDENTE,
            valor_servico="1500.00",
            descricao_servico="Suporte técnico",
            competencia="2026-12",
            payload={"data_competencia": "2026-12-15"},
            **campos,
        )
        sessao.add(fatura)
        await sessao.flush()
        return fatura

    async def _tenant(self, sessao, tenant):
        from app.db.models.tenant import Tenant

        return (
            await sessao.execute(select(Tenant).where(Tenant.id == uuid.UUID(tenant["id"])))
        ).scalar_one()

    async def test_desconto_incondicionado_vai_no_rps(self, sessao_db, prestador) -> None:
        from app.nfse import servico as emissao_service

        fatura = await self._fatura_pendente(sessao_db, prestador, valor_desconto="100.00")
        duble = TransporteMunicipal(GerarNfse=gerar_ok())

        documento = await emissao_service.emitir(
            sessao_db, await self._tenant(sessao_db, prestador), fatura, transporte_municipal=duble
        )

        assert documento.chave == CHAVE
        inf = dados_do_envio(duble.envios[0]["corpo"], Operacao.GERAR_NFSE)
        assert inf.findtext(f".//{N}DescontoIncondicionado") == "100.00"

    async def test_desconto_que_zera_o_servico_recusa(self, sessao_db, prestador) -> None:
        from app.nfse import servico as emissao_service

        fatura = await self._fatura_pendente(sessao_db, prestador, valor_desconto="1500.00")
        duble = TransporteMunicipal(GerarNfse=gerar_ok())

        with pytest.raises(emissao_service.ErroDeEmissao, match="desconto"):
            await emissao_service.emitir(
                sessao_db,
                await self._tenant(sessao_db, prestador),
                fatura,
                transporte_municipal=duble,
            )
        assert duble.envios == []

    async def test_sem_transporte_injetado_usa_o_do_tenant(
        self, sessao_db, prestador, monkeypatch
    ) -> None:
        from app.nfse import servico as emissao_service
        from app.nfse.abrasf204.transporte import TransporteAbrasfDoTenant

        duble = TransporteMunicipal(GerarNfse=gerar_ok())
        monkeypatch.setattr(
            TransporteAbrasfDoTenant, "enviar", lambda self, **kw: duble.enviar(**kw)
        )
        fatura = await self._fatura_pendente(sessao_db, prestador)

        documento = await emissao_service.emitir(
            sessao_db, await self._tenant(sessao_db, prestador), fatura
        )

        assert documento.chave == CHAVE
        assert duble.operacoes() == ["GerarNfse"]

    async def test_cancelamento_sem_transporte_injetado_usa_o_do_tenant(
        self, cliente, sessao_db, prestador, transporte, monkeypatch
    ) -> None:
        from app.nfse import cancelamento as cancelamento_service
        from app.nfse.abrasf204.transporte import TransporteAbrasfDoTenant

        emitida = await emitir(cliente, prestador, "cancelar-padrao")
        fatura = await _fatura(sessao_db, emitida.json()["invoice_id"])
        duble = TransporteMunicipal(CancelarNfse=cancelamento_ok())
        monkeypatch.setattr(
            TransporteAbrasfDoTenant, "enviar", lambda self, **kw: duble.enviar(**kw)
        )

        resposta = await cancelamento_service.cancelar(
            sessao_db,
            await self._tenant(sessao_db, prestador),
            fatura,
            c_motivo="2",
            x_motivo="Serviço não prestado ao cliente",
        )

        assert resposta.data_processamento == "2026-12-10T15:00:00"
        assert duble.operacoes() == ["CancelarNfse"]
        assert fatura.status is StatusFatura.CANCELADA


class TestReconciliacaoSemTrava:
    """A reconciliação municipal pergunta ao município sem trava e relê a fatura travada para gravar.

    Mesma regra da nacional (`app/nfse/servico.py::reconciliar_emissao`): trava não atravessa a rede.
    """

    async def _processando(self, cliente, sessao_db, prestador, transporte) -> uuid.UUID:
        transporte.respostas["GerarNfse"] = [ErroTransporteAbrasf("conexão caiu")]
        resposta = await emitir(cliente, prestador, "reconc-trava-0001")
        assert resposta.status_code == 502, resposta.text
        return (await sessao_db.execute(select(Invoice.id))).scalar_one()

    async def test_consulta_ao_municipio_sem_a_fatura_travada(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        invoice_id = await self._processando(cliente, sessao_db, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]

        async def sonda() -> bool:
            return await travada(sessao_db, Invoice, invoice_id)

        achados = sondar_travas(transporte, "ConsultarNfsePorRps", sonda)

        concluida = await cliente.post(
            f"/v1/emissoes/{invoice_id}/reconciliar", headers=cabecalho(prestador)
        )

        assert concluida.json()["status"] == StatusFatura.AUTORIZADA.value, concluida.text
        assert achados == [False]

    async def test_duas_reconciliacoes_simultaneas_gravam_uma_vez(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        invoice_id = await self._processando(cliente, sessao_db, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
        # Barreira, não `sleep`: as duas se encontram na rede, por mais que a segunda demore a chegar.
        transporte.segurar("ConsultarNfsePorRps", asyncio.Barrier(2).wait)

        primeira, segunda = await asyncio.gather(
            cliente.post(f"/v1/emissoes/{invoice_id}/reconciliar", headers=cabecalho(prestador)),
            cliente.post(f"/v1/emissoes/{invoice_id}/reconciliar", headers=cabecalho(prestador)),
        )

        # As duas perguntam ao município; só a primeira a travar a fatura depois da resposta grava, e a outra
        # devolve o que está gravado.
        assert (primeira.status_code, segunda.status_code) == (200, 200)
        assert primeira.json()["status"] == segunda.json()["status"] == "authorized"
        assert transporte.operacoes().count("ConsultarNfsePorRps") == 3
        sessao_db.expire_all()
        documentos = (
            (
                await sessao_db.execute(
                    select(FiscalDocument).where(FiscalDocument.invoice_id == invoice_id)
                )
            )
            .scalars()
            .all()
        )
        assert len(documentos) == 1
        tipos = [e.tipo for e in await _eventos(sessao_db, str(invoice_id))]
        assert tipos.count("autorizada") == 1

    async def test_resposta_atrasada_nao_grava_segundo_documento(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        invoice_id = await self._processando(cliente, sessao_db, prestador, transporte)
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
        original = transporte.enviar
        primeira_vez = [True]
        estava_travada: list[bool] = []

        async def enviar(**kwargs):
            if kwargs["acao_soap"].endswith("/ConsultarNfsePorRps") and primeira_vez.pop():
                primeira_vez.append(False)
                estava_travada.append(await travada(sessao_db, Invoice, invoice_id))
                if not estava_travada[-1]:
                    # Outra reconciliação, inteira, enquanto esta espera o município.
                    outra = await cliente.post(
                        f"/v1/emissoes/{invoice_id}/reconciliar", headers=cabecalho(prestador)
                    )
                    assert outra.json()["status"] == "authorized", outra.text
            return await original(**kwargs)

        transporte.enviar = enviar

        atrasada = await cliente.post(
            f"/v1/emissoes/{invoice_id}/reconciliar", headers=cabecalho(prestador)
        )

        assert estava_travada == [False]
        assert atrasada.status_code == 200, atrasada.text
        assert atrasada.json()["status"] == "authorized"
        sessao_db.expire_all()
        documentos = (
            (
                await sessao_db.execute(
                    select(FiscalDocument).where(FiscalDocument.invoice_id == invoice_id)
                )
            )
            .scalars()
            .all()
        )
        assert len(documentos) == 1


@pytest.mark.parametrize("exigibilidade", ["x", None, 4])
def test_exigibilidade_invalida_ou_sem_incidencia_nao_pede_o_municipio(exigibilidade) -> None:
    """Exigibilidade inválida é recusada pelo nome dela, não pela incidência; a 4 não está no E311."""
    from app.nfse.emissao_municipal import declaracoes_faltando

    extra = {**EXTRA_MUNICIPAL, "exigibilidade_iss": exigibilidade}
    del extra["municipio_incidencia"]
    faltando = declaracoes_faltando(extra, do_pedido=False)
    assert "municipio_incidencia" not in faltando
    assert ("exigibilidade_iss" in faltando) is (exigibilidade is None)
    assert declaracoes_faltando({}, do_pedido=True) == ["incentivo_fiscal"]
