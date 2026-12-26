"""Contraprova do lote ABRASF 2.04 (parecer DeepSeek de 2026-12-11): um teste por achado.

Cada classe nomeia o item do parecer. Onde o achado procedia, o teste falhava antes da correção; onde não
procedia, o teste prende o comportamento correto. Município fictício e retornos sintéticos no leiaute oficial,
como em `tests/test_nfse_emissao_municipal.py`.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import ClassVar

import pytest
from app.api.v1 import emissoes
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.municipio import EncodingXML, MunicipioNFSe
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.nfse import emissao_municipal
from app.nfse import servico as emissao_service
from app.nfse.abrasf204.driver import CredencialWs, ErroTransporteAbrasf
from app.nfse.abrasf204.esquema import NS_NFSE
from app.nfse.abrasf204.modelo import CpfCnpj, IdentificacaoPessoa
from app.nfse.abrasf204.roteamento import Emissor
from app.nfse.abrasf204.soap import Operacao
from app.nfse.constants import FUSO_BR
from app.nfse.regime import Regime
from scripts import registrar_municipios_abrasf as registro
from sqlalchemy import delete, select, text

from tests.apoio_abrasf204 import IBGE_FICTICIO, envelope_soap, resposta
from tests.apoio_emissao_municipal import (
    EXTRA_MUNICIPAL,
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
    registrar_municipio,
)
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
async def prestador(cliente, sessao_db):
    tenant = await criar_tenant(cliente)
    await configurar_municipal(cliente, sessao_db, tenant)
    await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)
    await registrar_municipio(sessao_db)
    return tenant


async def _config(sessao, tenant) -> TenantFiscalConfig:
    sessao.expire_all()
    return (
        await sessao.execute(
            select(TenantFiscalConfig).where(
                TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"])
            )
        )
    ).scalar_one()


async def _com_extra(sessao, tenant, **campos) -> None:
    config = await _config(sessao, tenant)
    config.extra = {**EXTRA_MUNICIPAL, **campos}
    await sessao.commit()


def _inf(transporte: TransporteMunicipal):
    return dados_do_envio(transporte.envios[0]["corpo"], Operacao.GERAR_NFSE).find(
        f"{N}Rps/{N}InfDeclaracaoPrestacaoServico"
    )


def _fatura_falsa(**campos) -> SimpleNamespace:
    valores = {
        "tomador_documento": None,
        "tomador_nome": None,
        "tomador_email": None,
        "valor_servico": Decimal("100.00"),
        "valor_desconto": Decimal("0"),
        "descricao_servico": "Servico",
        "competencia": "2026-10",
        "payload": None,
    }
    valores.update(campos)
    return SimpleNamespace(**valores)


def _config_falsa(**extra) -> SimpleNamespace:
    return SimpleNamespace(
        extra={**EXTRA_MUNICIPAL, **extra},
        serie_dps="A1",
        municipio_ibge=IBGE_FICTICIO,
        cnae_principal=None,
        simples_nacional=False,
        optante_mei=False,
        inscricao_municipal="12345",
    )


PRESTADOR = IdentificacaoPessoa(CpfCnpj(cnpj="11222333000181"))


class TestItem01Competencia:
    """Procedia: o RPS saía com a competência no dia da emissão, qualquer que fosse a pedida
    (tests/test_nfse_competencia.py). As duas datas do RPS são independentes."""

    def test_competencia_nao_e_a_data_de_emissao(self) -> None:
        agora = datetime(2026, 12, 10, 9, 30, tzinfo=FUSO_BR)
        rps = emissao_municipal.rps_da_fatura(
            _fatura_falsa(competencia="2026-10"),
            _config_falsa(),
            prestador=PRESTADOR,
            agora=agora,
            competencia=date(2026, 10, 30),
            regime=Regime(simples_nacional=False, optante_mei=False),
        )
        assert (rps.competencia, rps.data_emissao) == (date(2026, 10, 30), date(2026, 12, 10))

    def test_dps_nacional_sem_competencia_usa_o_dia_da_emissao(self) -> None:
        from app.nfse.dps import (
            DpsInput,
            Prestador,
            Tributacao,
            dps_para_bytes,
        )

        agora = datetime(2026, 12, 10, 9, 30, tzinfo=FUSO_BR)
        dps = dps_para_bytes(
            DpsInput(
                ambiente=AmbienteFiscal.HOMOLOGACAO,
                c_mun_emissor="5208707",
                serie=1,
                n_dps=1,
                dh_emi=agora,
                prestador=Prestador(documento="11222333000181", op_simp_nac="1"),
                c_trib_nac="010701",
                c_loc_prestacao="5208707",
                x_desc_serv="Servico",
                valor=Decimal("100.00"),
                tributacao=Tributacao(trib_issqn="1", tp_ret_issqn="1"),
            )
        )
        assert b"<dCompet>2026-12-10</dCompet>" in dps


class TestItem02IssRetido:
    """Procede: `iss_retido` vem da configuração; retido exige tomador identificado e vai com o responsável."""

    async def test_retido_declarado_vai_no_rps(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        await _com_extra(sessao_db, prestador, iss_retido=True)
        criada = await emitir(
            cliente,
            prestador,
            "retido-0001",
            tomador_documento="12345678909",
            tomador_nome="Cliente",
        )
        assert criada.status_code == 201, criada.text
        assert _inf(transporte).findtext(f"{N}Servico/{N}IssRetido") == "1"
        assert _inf(transporte).findtext(f"{N}Servico/{N}ResponsavelRetencao") == "1"

    async def test_retido_sem_tomador_identificado_recusa(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        await _com_extra(sessao_db, prestador, iss_retido=True)
        criada = await emitir(cliente, prestador, "retido-0002")
        assert criada.status_code == 422, criada.text
        assert "tomador identificado" in criada.json()["detail"]
        assert transporte.envios == []

    async def test_retencao_que_nao_e_booleano_recusa(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        await _com_extra(sessao_db, prestador, iss_retido="talvez")
        criada = await emitir(cliente, prestador, "retido-0003")
        assert criada.status_code == 422, criada.text
        assert "`iss_retido` inválido" in criada.json()["detail"]


class TestItem03NumeroNaoConsumido:
    """Procede: o RPS é montado e validado no XSD antes da reserva do número."""

    @pytest.mark.parametrize(
        ("extra", "campos", "trecho"),
        [
            ({"item_lista_servico": None}, {}, "item_lista_servico"),
            ({}, {"tomador_documento": "123", "tomador_nome": "X"}, "3 caracteres"),
            ({"item_lista_servico": "item-longo-demais"}, {}, "leiaute ABRASF 2.04"),
        ],
        ids=["configuracao", "tomador", "xsd"],
    )
    async def test_recusa_local_nao_gasta_numero(
        self, cliente, sessao_db, prestador, transporte, extra, campos, trecho
    ) -> None:
        await _com_extra(sessao_db, prestador, **extra)
        criada = await emitir(cliente, prestador, f"numero-{trecho[:6]}", **campos)
        assert criada.status_code == 422, criada.text
        assert trecho in criada.json()["detail"]
        assert (await _config(sessao_db, prestador)).proximo_numero_dps == 1
        assert transporte.envios == []

    async def test_falha_de_assinatura_depois_da_reserva_marca_erro(
        self, cliente, sessao_db, prestador, transporte, monkeypatch
    ) -> None:
        """O que só falha ao assinar (já com número) não sai e deixa a fatura em erro, com evento."""
        from app.nfse.abrasf204 import assinatura

        def recusar(*_args, **_kwargs):
            raise assinatura.ErroAssinaturaAbrasf("chave privada ilegível")

        monkeypatch.setattr(assinatura, "assinar", recusar)
        criada = await emitir(cliente, prestador, "assinatura-0001")

        assert criada.status_code == 422, criada.text
        assert "chave privada ilegível" in criada.json()["detail"]
        assert transporte.envios == []
        fatura = (await sessao_db.execute(select(Invoice))).scalar_one()
        assert fatura.status is StatusFatura.ERRO
        eventos = await _eventos(sessao_db, str(fatura.id), "erro_local")
        assert [e.tipo for e in eventos] == ["erro_local"]
        assert eventos[0].requisicao == {"numero_dps": 1}, "o evento diz qual número gastou"


async def _autorizada(cliente, prestador) -> str:
    criada = await emitir(cliente, prestador, f"cancelar-{uuid.uuid4().hex[:8]}")
    assert criada.status_code == 201, criada.text
    return criada.json()["invoice_id"]


async def _cancelar(cliente, prestador, invoice_id: str):
    return await cliente.post(
        f"/v1/emissoes/{invoice_id}/cancelamento",
        json={"c_motivo": "1", "x_motivo": "Erro na emissão da nota de teste"},
        headers=cabecalho(prestador),
    )


async def _eventos(sessao, invoice_id: str, tipo: str) -> list[InvoiceEvent]:
    sessao.expire_all()
    return list(
        (
            await sessao.execute(
                select(InvoiceEvent).where(
                    InvoiceEvent.invoice_id == uuid.UUID(invoice_id), InvoiceEvent.tipo == tipo
                )
            )
        ).scalars()
    )


class TestItem04XmlDoEventoRecuperado:
    """Procede: cancelamento confirmado só pela consulta não grava o XML da NFS-e como XML do evento."""

    async def test_evento_recuperado_sem_xml_da_nota(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        invoice_id = await _autorizada(cliente, prestador)
        transporte.respostas["CancelarNfse"] = [ErroTransporteAbrasf("timeout")]
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok(cancelada=True)]

        cancelada = await _cancelar(cliente, prestador, invoice_id)

        assert cancelada.status_code == 200, cancelada.text
        assert cancelada.json()["data_processamento"] is None
        (evento,) = await _eventos(sessao_db, invoice_id, "cancelamento")
        assert evento.xml_evento is None
        assert evento.resposta == {
            "data_processamento": None,
            "confirmado_por": "ConsultarNfsePorRps",
        }


class TestItem05Sequencia:
    """Não procede: `sequencia=1` é a do único cancelamento da nota, como no nacional (cancelamento.py);
    tentativa falha e cancelamento convivem sem restrição única, e um segundo cancelamento é recusado."""

    async def test_falha_e_sucesso_convivem_e_nao_ha_segundo_cancelamento(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        invoice_id = await _autorizada(cliente, prestador)
        transporte.respostas["CancelarNfse"] = [cancelamento_recusado(), cancelamento_ok()]

        assert (await _cancelar(cliente, prestador, invoice_id)).status_code == 502
        assert (await _cancelar(cliente, prestador, invoice_id)).status_code == 200
        segunda = await _cancelar(cliente, prestador, invoice_id)

        assert segunda.status_code == 409, segunda.text
        assert "já está cancelada" in segunda.json()["detail"]
        falhas = [e.sequencia for e in await _eventos(sessao_db, invoice_id, "cancelamento_falhou")]
        registrados = [e.sequencia for e in await _eventos(sessao_db, invoice_id, "cancelamento")]
        assert (falhas, registrados) == ([1], [1])


class TestItem06ReconciliacaoConcorrente:
    """Procede: duas reconciliações da mesma fatura gravam um só documento.

    A garantia mudou de forma em 90cda88 (trava não atravessa a rede, como a nacional em 3c86c9d): a segunda não
    espera mais a primeira; as duas perguntam ao município e só a que relê a fatura travada ainda `PROCESSANDO`
    grava. Determinístico, sem relógio: a primeira para dentro do transporte até a segunda terminar.
    """

    async def test_a_resposta_atrasada_encontra_a_fatura_concluida_e_nao_grava(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        from app.db.session import obter_sessionmaker

        transporte.respostas["GerarNfse"] = [ErroTransporteAbrasf("timeout")]
        criada = await emitir(cliente, prestador, "concorrente-0001")
        assert criada.status_code == 502, criada.text
        invoice_id = (await sessao_db.execute(select(Invoice.id))).scalar_one()
        tenant = (
            await sessao_db.execute(select(Tenant).where(Tenant.id == uuid.UUID(prestador["id"])))
        ).scalar_one()

        dentro = asyncio.Event()
        liberar = asyncio.Event()

        async def consulta_parada(corpo: bytes) -> bytes:
            dentro.set()
            await liberar.wait()
            return consulta_ok()

        class Transporte:
            def __init__(self, *, parar: bool) -> None:
                self.chamadas = 0
                self.parar = parar

            async def enviar(self, **_campos) -> bytes:
                self.chamadas += 1
                # Só a primeira para; a segunda, se chegasse a consultar, responderia na hora.
                return await consulta_parada(b"") if self.parar else consulta_ok()

        primeira_transporte = Transporte(parar=True)
        segunda_transporte = Transporte(parar=False)

        async def reconciliar(transporte_municipal) -> Exception | None:
            async with obter_sessionmaker()() as sessao:
                try:
                    await emissao_service.reconciliar_emissao(
                        sessao,
                        tenant=await sessao.get(Tenant, tenant.id),
                        invoice_id=invoice_id,
                        transporte_municipal=transporte_municipal,
                    )
                    await sessao.commit()
                except emissao_service.ReconciliacaoInvalida as exc:
                    await sessao.rollback()
                    return exc
            return None

        primeira = asyncio.create_task(reconciliar(primeira_transporte))
        await dentro.wait()
        # Com a primeira parada no meio da consulta, a segunda vai até o fim: nenhuma trava a segura.
        assert not await _alguem_esperando_lock(sessao_db)
        assert await reconciliar(segunda_transporte) is None
        assert segunda_transporte.chamadas == 1
        liberar.set()
        assert await primeira is None

        documentos = (await sessao_db.execute(select(FiscalDocument))).scalars().all()
        assert len(documentos) == 1
        sessao_db.expire_all()
        assert (await sessao_db.get(Invoice, invoice_id)).status is StatusFatura.AUTORIZADA


async def _alguem_esperando_lock(sessao) -> bool:
    # `pg_locks` é do servidor inteiro: só quem espera neste banco interessa. A espera por linha é `transactionid`,
    # sem `database`: o banco vem da conexão que espera.
    linha = await sessao.execute(
        text(
            "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
            "WHERE NOT l.granted AND a.datname = current_database()"
        )
    )
    await sessao.commit()
    return bool(linha.scalar_one())


class TestItem07Ambiente:
    """Procede: ambiente fora de `AmbienteFiscal` é erro, não homologação."""

    @pytest.mark.parametrize(
        ("valor", "esperado"), [("producao", "producao"), ("homologacao", "homologacao")]
    )
    def test_ambientes_conhecidos(self, valor, esperado) -> None:
        assert emissao_municipal._ambiente(valor) == esperado

    @pytest.mark.parametrize("valor", ["simulacao", "2", ""])
    def test_ambiente_desconhecido_e_erro(self, valor) -> None:
        with pytest.raises(ValueError):
            emissao_municipal._ambiente(valor)


class TestItem08ReprDoEmissor:
    """Não procede: `CredencialWs` tem `repr=False` nos campos e `__repr__` mascarado (driver.py); a prova de
    integração é `test_abrasf204_roteamento.py::TestCredencial::test_exigida_vem_do_cofre_e_nao_vaza`."""

    def test_repr_do_emissor_nao_mostra_credencial(self) -> None:
        emissor = Emissor(
            rota="abrasf_2_04",
            motivo="teste",
            credencial=CredencialWs(usuario="usuario-secreto", senha="senha-secreta"),
        )
        texto = repr(emissor)
        assert "usuario-secreto" not in texto and "senha-secreta" not in texto
        assert "CredencialWs(***)" in texto


class TestItem09ScriptNaoSobrescreveLeiaute:
    """Procede: município registrado com outro encoding/namespace não é sobrescrito em silêncio."""

    CODIGO = "1100023"  # Ariquemes/RO, do catálogo IBGE versionado
    FONTES: ClassVar[dict[str, str]] = {"F-TESTE": "https://nfse.prefeitura-ficticia.test/ws?WSDL"}

    def _registros(self):
        return registro.validar(
            {
                "municipios": [
                    {
                        "codigo_ibge": self.CODIGO,
                        "provedor": "abrasf_2_04",
                        "versao_layout": "2.04",
                        "ambientes": {
                            "homologacao": {
                                "url": "https://nfse.prefeitura-ficticia.test/ws",
                                "fonte_id": "F-TESTE",
                            }
                        },
                    }
                ]
            },
            fontes=self.FONTES,
            ibge={self.CODIGO: {"codigo_ibge": self.CODIGO, "nome": "Ariquemes", "uf": "RO"}},
        )

    @pytest.fixture
    async def limpo(self, sessao_db):
        await sessao_db.execute(
            delete(MunicipioNFSe).where(MunicipioNFSe.codigo_ibge == self.CODIGO)
        )
        await sessao_db.commit()
        yield sessao_db
        await sessao_db.execute(
            delete(MunicipioNFSe).where(MunicipioNFSe.codigo_ibge == self.CODIGO)
        )
        await sessao_db.commit()

    async def test_outro_encoding_recusa_e_nao_grava(self, limpo) -> None:
        await registrar_municipio(
            limpo, self.CODIGO, encoding=EncodingXML.ISO8859_1, provedor="ginfes"
        )
        with pytest.raises(registro.CadastroInvalido, match="ISO-8859-1"):
            await registro.aplicar(self._registros(), dry_run=False)
        limpo.expire_all()
        linha = await limpo.get(MunicipioNFSe, self.CODIGO)
        assert str(linha.provedor) == "ginfes"

    async def test_namespace_do_204_e_preservado(self, limpo) -> None:
        await registrar_municipio(limpo, self.CODIGO, namespace_xml=NS_NFSE)
        await registro.aplicar(self._registros(), dry_run=False)
        limpo.expire_all()
        assert (await limpo.get(MunicipioNFSe, self.CODIGO)).namespace_xml == NS_NFSE

    def test_main_relata_a_recusa(self, monkeypatch, tmp_path, capsys) -> None:
        async def recusar(_registros, *, dry_run):
            raise registro.CadastroInvalido("1100023: já registrado com encoding 'ISO-8859-1'")

        monkeypatch.setattr(registro, "carregar", lambda _arquivo: self._registros())
        monkeypatch.setattr(registro, "aplicar", recusar)
        assert registro.main(["--arquivo", str(tmp_path / "x.json")]) == 2
        assert "ISO-8859-1" in capsys.readouterr().out


class TestItem10MesmoHost:
    """Não procede: a regra é deliberada (URL que a fonte não documenta não entra). Prova:
    `test_registrar_municipios_abrasf.py::TestRegras::test_entrada_recusada[host_divergente]`."""

    def test_url_com_host_da_fonte_entra(self) -> None:
        (item,) = registro.validar(
            {
                "municipios": [
                    {
                        "codigo_ibge": "1100015",
                        "provedor": "abrasf_2_04",
                        "versao_layout": "2.04",
                        "ambientes": {
                            "producao": {"url": "https://ws.fonte.test/nfse", "fonte_id": "F"}
                        },
                    }
                ]
            },
            fontes={"F": "https://ws.fonte.test/nfse?WSDL"},
            ibge={"1100015": {"codigo_ibge": "1100015", "nome": "X", "uf": "RO"}},
        )
        assert item.url_producao == "https://ws.fonte.test/nfse"


class TestItem11EvidenciaDaMatriz:
    """Não procede (artefato do revisor, que não viu `tests/`): as evidências citadas existem."""

    def test_evidencias_citadas_existem(self) -> None:
        from scripts import matriz

        for caminho in (matriz._EVIDENCIA_ABRASF_FLUXO, matriz._EVIDENCIA_ABRASF_MTLS):
            assert (matriz.RAIZ / caminho).is_file(), caminho


class TestItem12FalhaLocalNoCancelamento:
    """Procede: o pedido que não saiu fica registrado como `cancelamento_falhou` e a rota preserva o evento."""

    async def test_falha_local_registra_evento(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        invoice_id = await _autorizada(cliente, prestador)
        documento = (
            await sessao_db.execute(
                select(FiscalDocument).where(FiscalDocument.invoice_id == uuid.UUID(invoice_id))
            )
        ).scalar_one()
        documento.resposta_bruta = {**documento.resposta_bruta, "numero_nfse": "9" * 16}
        await sessao_db.commit()

        resposta_rota = await _cancelar(cliente, prestador, invoice_id)

        assert resposta_rota.status_code == 409, resposta_rota.text
        (falha,) = await _eventos(sessao_db, invoice_id, "cancelamento_falhou")
        assert falha.resposta["tipo"] == "validacao_local"
        assert transporte.operacoes() == ["GerarNfse"]


class TestItem13AssinaturaDoResolvedor:
    """Não procede: todos os chamadores de `resolver_emissor` usam a assinatura nova."""

    def test_nenhum_chamador_passa_transporte(self) -> None:
        import ast
        from pathlib import Path

        raiz = Path(__file__).resolve().parents[1]
        antigos = []
        for arquivo in [*raiz.joinpath("app").rglob("*.py"), *raiz.joinpath("tests").rglob("*.py")]:
            for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
                if (
                    isinstance(no, ast.Call)
                    and getattr(no.func, "id", getattr(no.func, "attr", None)) == "resolver_emissor"
                    and any(palavra.arg == "transporte" for palavra in no.keywords)
                ):
                    antigos.append(f"{arquivo.name}:{no.lineno}")
        assert antigos == []


class TestItem14CnpjAlfanumerico:
    """Procede: o RPS e as comparações usam `normalizar_cnpj` (o mesmo de `notasbr.cadastros`)."""

    def test_cnpj_alfanumerico_preserva_as_letras(self) -> None:
        assert emissao_municipal._cpf_cnpj("12.abc.345/01de-35", papel="prestador") == CpfCnpj(
            cnpj="12ABC34501DE35"
        )

    def test_cpf_continua_cpf(self) -> None:
        assert emissao_municipal._cpf_cnpj("123.456.789-09", papel="tomador") == CpfCnpj(
            cpf="12345678909"
        )

    def test_comparacao_nao_confunde_cnpjs_com_os_mesmos_digitos(self) -> None:
        from notasbr.cadastros import normalizar_cnpj

        assert normalizar_cnpj("12ABC34501DE35") != normalizar_cnpj("12XYZ34501QR35")


class TestItem15ListaVazia:
    """Não procede: sucesso do driver exige `CompNfse`; `ListaNfse` vazia é retorno fora do leiaute e vira
    desfecho ambíguo consultado por RPS, sem `IndexError`."""

    async def test_lista_vazia_e_ambiguo(self, cliente, prestador, transporte) -> None:
        transporte.respostas["GerarNfse"] = [
            envelope_soap(
                Operacao.GERAR_NFSE, resposta("GerarNfseResposta", "<ListaNfse></ListaNfse>")
            )
        ]
        transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
        criada = await emitir(cliente, prestador, "lista-vazia-0001")
        assert criada.status_code == 201, criada.text
        assert transporte.operacoes() == ["GerarNfse", "ConsultarNfsePorRps"]


class TestItem16Fuso:
    """Não procede: instantes em UTC em coluna `timestamptz`, como o nacional (`_persistir_autorizacao`);
    o fuso de Brasília vale para as datas do documento (emissão/competência), não para o instante gravado."""

    async def test_instantes_com_fuso(self, cliente, sessao_db, prestador, transporte) -> None:
        criada = await emitir(cliente, prestador, "fuso-0001")
        sessao_db.expire_all()
        documento = (await sessao_db.execute(select(FiscalDocument))).scalar_one()
        fatura = (await sessao_db.execute(select(Invoice))).scalar_one()
        assert criada.status_code == 201
        assert documento.emitido_em.utcoffset() is not None
        assert fatura.processada_em.utcoffset() is not None


class TestPonto3SemPresuncao:
    """Riscos do relatório anterior fechados: declaração fiscal ausente recusa, não é presumida."""

    @pytest.mark.parametrize("campo", ["exigibilidade_iss", "incentivo_fiscal", "iss_retido"])
    async def test_declaracao_ausente_recusa(
        self, cliente, sessao_db, prestador, transporte, campo
    ) -> None:
        await _com_extra(sessao_db, prestador, **{campo: None})
        criada = await emitir(cliente, prestador, f"ausente-{campo[:8]}")
        assert criada.status_code == 422, criada.text
        assert f"`{campo}`" in criada.json()["detail"]
        assert transporte.envios == []

    @pytest.mark.parametrize("valor", [9, "x"])
    async def test_exigibilidade_invalida(
        self, cliente, sessao_db, prestador, transporte, valor
    ) -> None:
        await _com_extra(sessao_db, prestador, exigibilidade_iss=valor)
        criada = await emitir(cliente, prestador, f"exigibilidade-{valor}")
        assert criada.status_code == 422, criada.text
        assert "tsExigibilidadeISS" in criada.json()["detail"]

    async def test_exigibilidade_suspensa_exige_processo(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        await _com_extra(sessao_db, prestador, exigibilidade_iss=6)
        sem = await emitir(cliente, prestador, "suspensa-0001")
        assert sem.status_code == 422, sem.text
        assert "numero_processo" in sem.json()["detail"]

        await _com_extra(sessao_db, prestador, exigibilidade_iss=6, numero_processo="123/2026")
        com = await emitir(cliente, prestador, "suspensa-0002")
        assert com.status_code == 201, com.text
        assert _inf(transporte).findtext(f"{N}Servico/{N}ExigibilidadeISS") == "6"
        assert _inf(transporte).findtext(f"{N}Servico/{N}NumeroProcesso") == "123/2026"

    async def test_declaracoes_vao_como_configuradas(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        await _com_extra(sessao_db, prestador, exigibilidade_iss=3, incentivo_fiscal=True)
        criada = await emitir(cliente, prestador, "declarado-0001")
        assert criada.status_code == 201, criada.text
        assert _inf(transporte).findtext(f"{N}Servico/{N}ExigibilidadeISS") == "3"
        assert _inf(transporte).findtext(f"{N}IncentivoFiscal") == "1"
        assert _inf(transporte).findtext(f"{N}Servico/{N}IssRetido") == "2"

    async def test_tomador_com_documento_e_sem_nome_recusa(
        self, cliente, prestador, transporte
    ) -> None:
        criada = await emitir(cliente, prestador, "sem-nome-0001", tomador_documento="12345678909")
        assert criada.status_code == 422, criada.text
        assert "RazaoSocial" in criada.json()["detail"]
        assert transporte.envios == []
