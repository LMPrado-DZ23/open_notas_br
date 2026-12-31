"""Rotas de evento do CT-e (modelo 57): cancelamento e carta de correção, com persistência.

Rota HTTP real, PostgreSQL real e transporte SOAP falso: nada fala com a SEFAZ. O CT-e de cada teste sai da
rota de emissão (`/cte/emitir`), com protocolo gravado. O registro é o mesmo do CT-e OS
(`app.cte.evento_registro`); o que se prova aqui, para o modelo 57 (MOC CT-e 4.00, Visão Geral):

- **135 cancela e grava o `procEventoCTe`** validado no XSD; recusa não cancela e não consome sequência;
- **duplicidade é 631** (§5, regra N16): no cancelamento é aceite sem prova; **573 não é duplicidade no CT-e**
  (é da NF-e) e volta como recusa — antes era aceito e marcava o CT-e como cancelado;
- **cancelamento sempre com `nSeqEvento = 1`** (§6.2.1, O01). O teste antigo `test_sequencia_incrementa`
  esperava 2 no segundo cancelamento: era o `max + 1` que o autorizador recusa com 636. Agora o segundo
  pedido devolve o gravado, sem transmitir;
- carta de correção de 1 a 20 (§6.4.1, O01): conteúdo novo sai na sequência seguinte, igual à última
  registrada não retransmite, pendente repetida sai na mesma sequência, 631 sem pendente nossa é 409;
- **a intenção é gravada antes do envio**: queda é 504 retentável com a tentativa pendente, e a repetição
  resolve;
- recusas conferíveis aqui não vão ao autorizador: CT-e cancelado (218), cancelamento com CC-e registrada
  (O14, 523), CT-e sem autorização, XML fora do XSD (422 `REGRA_LEIAUTE`);
- SOAP Fault, queda e circuito aberto são 504; os dois primeiros deixam a tentativa pendente;
- chave do caminho só com 44 dígitos ASCII: dígito de outro alfabeto é 422;
- chave de outro tenant é 404, sem transmitir.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from app.core.resiliencia import registro_padrao
from app.cte import cancelamento
from app.cte.evento import SCHEMA_DO_DETALHE, SCHEMA_EVENTO
from app.cte.evento_retorno import SCHEMA_PROC
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.invoice import FiscalDocument, NfeEvento
from lxml import etree
from sqlalchemy import select, update

from tests.disputa import outro_envio_no_meio
from tests.test_cteos_nao_aplicavel import MOC, _paginas
from tests.test_transporte_schemas import cte

NS_CTE = "http://www.portalfiscal.inf.br/cte"
NS_SERVICO = "http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoEventoV4"
CHAVE = cte()["chave"]
#: Dígitos fora do ASCII que `\\d` aceitava (escritos por código para não esconder o caractere).
DIGITO_ARABE = chr(0x0661)  # ARABIC-INDIC DIGIT ONE
DIGITO_LARGO = chr(0xFF11)  # FULLWIDTH DIGIT ONE
PROTOCOLO_EVENTO = "135260000000002"
CORRECAO = {"grupo": "ide", "campo": "natOp", "valor": "PRESTACAO DE SERVICO"}
SCHEMAS = SCHEMA_EVENTO.parent


def ret_evento(
    cstat: str = "135",
    *,
    tipo: str = "110111",
    sequencia: int = 1,
    protocolo: str | None = PROTOCOLO_EVENTO,
    motivo: str = "Evento registrado",
    tp_amb: str = "2",
    soap: bool = True,
) -> bytes:
    """`retEventoCTe` 4.00 na ordem do `TRetEvento` (`eventoCTeTiposBasico_v4.00.xsd`)."""
    registro = (
        f"<dhRegEvento>2026-12-03T10:00:00-03:00</dhRegEvento><nProt>{protocolo}</nProt>"
        if protocolo
        else ""
    )
    retorno = (
        f'<retEventoCTe xmlns="{NS_CTE}" versao="4.00"><infEvento><tpAmb>{tp_amb}</tpAmb>'
        "<verAplic>SVRS</verAplic><cOrgao>52</cOrgao>"
        f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo><chCTe>{CHAVE}</chCTe>"
        f"<tpEvento>{tipo}</tpEvento><xEvento>Evento CT-e</xEvento><nSeqEvento>{sequencia}</nSeqEvento>"
        f"{registro}</infEvento></retEventoCTe>"
    )
    if not soap:
        return retorno.encode()
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f"{retorno}</soap:Body></soap:Envelope>"
    ).encode()


def schema(arquivo) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(arquivo)))


async def _emitir_cte(cliente, cabecalho) -> None:
    """Emite pelo caminho que **persiste** (com protocolo) — a rota `/cte` só gera XML."""
    resposta = await cliente.post(
        "/v1/transportes/cte/emitir",
        json=cte(data_emissao="2026-11-26T12:00:00"),
        headers=cabecalho,
    )
    assert resposta.status_code == 200, resposta.text


RET_CTE_AUTORIZADO = (
    f'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
    f'<retCTe xmlns="{NS_CTE}" versao="4.00"><tpAmb>2</tpAmb><cUF>52</cUF>'
    "<verAplic>SVRS</verAplic><cStat>100</cStat><xMotivo>Autorizado</xMotivo>"
    '<protCTe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
    f"<chCTe>{CHAVE}</chCTe><dhRecbto>2026-12-03T10:00:00-03:00</dhRecbto>"
    "<nProt>135260000000001</nProt><digVal>YWJjZA==</digVal><cStat>100</cStat>"
    "<xMotivo>Autorizado</xMotivo></infProt></protCTe></retCTe>"
    "</soap:Body></soap:Envelope>"
).encode()


@pytest.fixture(autouse=True)
def prazo_em_aberto(monkeypatch):
    """O CT-e daqui tem data fixa: o aviso das 168 h não pode depender do dia em que o teste roda."""
    monkeypatch.setattr(cancelamento, "agora", lambda: datetime(2026, 11, 1, tzinfo=UTC))


@pytest.fixture(autouse=True)
def circuitos_limpos():
    """Falha simulada de um teste não pode abrir o circuito da UF para o seguinte."""
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints(sessao_db) -> None:
    """Endpoints oficiais de emissão **e** de evento, em homologação de GO."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    for servico, url in (
        (
            ServicoSefaz.CTE_RECEPCAO_SINC,
            "https://cte-homologacao.svrs.rs.gov.br/ws/CTeRecepcaoSincV4/CTeRecepcaoSincV4.asmx",
        ),
        (
            ServicoSefaz.CTE_RECEPCAO_EVENTO,
            "https://cte-homologacao.svrs.rs.gov.br/ws/CTeRecepcaoEventoV4/CTeRecepcaoEventoV4.asmx",
        ),
    ):
        sessao_db.add(
            WebserviceSefaz(
                modelo="57",
                uf="GO",
                ambiente="2",
                servico=servico,
                url=url,
                versao_layout="4.00",
                versao_soap="1.2",
                fonte_url="https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx",
                autorizador="SVRS",
            )
        )
    await sessao_db.commit()


@pytest.fixture
async def documento_cte(cliente, tenant_pronto, transporte_falso, endpoints) -> None:
    """Emitir grava o CT-e (com protocolo simulado) para depois haver o que cancelar."""
    transporte_falso["resposta"] = RET_CTE_AUTORIZADO
    await _emitir_cte(cliente, tenant_pronto["cabecalho"])


@pytest.fixture
def capturar(transporte_falso):
    """Responde o combinado (ou levanta a exceção combinada) e guarda cada envelope enviado."""
    enviados: list[dict] = []
    estado: dict = {"resposta": ret_evento()}

    async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append({"url": url, "corpo": corpo})
        resposta = estado["resposta"]
        if isinstance(resposta, BaseException):
            raise resposta
        return resposta

    transporte_falso["impl"] = impl
    return estado, enviados


@pytest.fixture
async def endpoint_evento(sessao_db) -> None:
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    sessao_db.add(
        WebserviceSefaz(
            modelo="57",
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.CTE_RECEPCAO_EVENTO,
            url="https://cte-homologacao.svrs.rs.gov.br/ws/CTeRecepcaoEventoV4/CTeRecepcaoEventoV4.asmx",
            versao_layout="4.00",
            versao_soap="1.2",
            fonte_url="https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx",
            autorizador="SVRS",
        )
    )
    await sessao_db.commit()


JUSTIFICATIVA = "erro de digitacao no valor da prestacao de servico"


def evento_enviado(corpo: bytes) -> etree._Element:
    dados = etree.fromstring(corpo).find(f".//{{{NS_SERVICO}}}cteDadosMsg")
    assert dados is not None, "wrapper cteDadosMsg ausente ou em namespace errado"
    return etree.fromstring(etree.tostring(dados[0]))


async def _documento(sessao_db) -> FiscalDocument:
    sessao_db.expire_all()
    return (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
    ).scalar_one()


async def _eventos(sessao_db) -> list[NfeEvento]:
    sessao_db.expire_all()
    return list(
        (
            await sessao_db.execute(
                select(NfeEvento).order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
            )
        )
        .scalars()
        .all()
    )


async def cancelar(cliente, cabecalho, *, chave: str = CHAVE, **extra):
    return await cliente.post(
        f"/v1/transportes/cte/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA, **extra},
        headers=cabecalho,
    )


async def corrigir(cliente, cabecalho, *correcoes: dict):
    return await cliente.post(
        f"/v1/transportes/cte/{CHAVE}/carta-correcao",
        json={"correcoes": list(correcoes or (CORRECAO,))},
        headers=cabecalho,
    )


@pytest.mark.parametrize(
    "resposta",
    [
        ret_evento(soap=False),
        ret_evento("134", soap=False),
        ret_evento("631", motivo="Rejeicao: Duplicidade de evento", protocolo=None, soap=False),
        ret_evento("573", motivo="Rejeicao: codigo da NF-e", protocolo=None, soap=False),
        ret_evento("135", tipo="110110", sequencia=2, soap=False),
    ],
)
def test_respostas_seguem_o_xsd(resposta: bytes) -> None:
    assert schema(SCHEMAS / "retEventoCTe_v4.00.xsd").validate(etree.fromstring(resposta))


class TestFonteOficial:
    """As regras citadas no serviço, lidas no MOC CT-e 4.00 versionado (SHA-256 no manifesto)."""

    def test_duplicidade_de_evento_e_631_regra_n16(self) -> None:
        pagina = _paginas(MOC)[54]  # §5, p. 55
        assert re.search(
            r"N16 Verificar duplicidade do evento \(cOrgao \+ tpEvento \+ chCte \+ nSeqEvento\) "
            r"Obrig\. 631 Rej\. Rejeição: Duplicidade de evento",
            pagina,
        )

    def test_573_nao_aparece_no_moc_do_cte(self) -> None:
        assert not [n for n, pagina in enumerate(_paginas(MOC)) if re.search(r"\b573\b", pagina)]

    def test_registro_homologado_e_135_134_ou_136(self) -> None:
        assert "homologação do evento cStat=135, 134 ou cStat=136" in _paginas(MOC)[52]  # §5, p. 53

    def test_cancelamento_so_com_sequencia_1(self) -> None:
        pagina = _paginas(MOC)[60]  # §6.2.1, p. 61
        assert re.search(
            r"6\.2\.1 Validação das Regras Específicas do Evento .*?O01 Verificar se o nSeqEvento é "
            r"maior que o valor permitido \(=1\) Obrig\. 636",
            pagina,
        )

    def test_carta_de_correcao_de_1_a_20(self) -> None:
        pagina = _paginas(MOC)[65]  # §6.4.1, p. 66
        assert re.search(
            r"6\.4\.1 Validação das Regras Específicas do Evento .*?O01 Verificar se o nSeqEvento é "
            r"maior que o valor permitido \(1-20\) Obrig\. 636",
            pagina,
        )


class TestCancelamento:
    async def test_135_marca_cancelado_e_grava_a_prova(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        _estado, enviados = capturar

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert resposta.json() == {
            "chave": CHAVE,
            "tipo_evento": "110111",
            "sequencia": 1,
            "cstat": "135",
            "motivo": "Evento registrado",
            "protocolo": PROTOCOLO_EVENTO,
            "aceito": True,
            "duplicado": False,
            "comprovado": True,
            "avisos": [],
        }
        evento = evento_enviado(enviados[0]["corpo"])
        assert schema(SCHEMA_EVENTO).validate(evento)
        assert evento.findtext(f".//{{{NS_CTE}}}nSeqEvento") == "1"
        assert evento.findtext(f".//{{{NS_CTE}}}nProt") == "135260000000001"

        documento = await _documento(sessao_db)
        assert documento.cancelado_em is not None
        [gravado] = await _eventos(sessao_db)
        assert (gravado.cstat, gravado.sequencia) == ("135", 1)
        proc = etree.fromstring((gravado.proc_evento or "").encode("utf-8"))
        assert schema(SCHEMA_PROC).validate(proc)

        auditoria = (
            (
                await sessao_db.execute(
                    select(AuditoriaEvento).where(AuditoriaEvento.acao == "cte.evento")
                )
            )
            .scalars()
            .all()
        )
        assert [(item.recurso_id, item.resultado) for item in auditoria] == [(CHAVE, "135")]

    async def test_631_duplicado_conta_como_aceite_sem_prova(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento(
            "631", motivo="Rejeicao: Duplicidade de evento", protocolo=None
        )

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert (corpo["aceito"], corpo["duplicado"], corpo["comprovado"]) == (True, True, False)
        # O 631 não diz qual autorização foi cancelada: quem prova é o evento que a consulta lista.
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_573_e_recusa_e_nao_cancela(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        """573 é a duplicidade da NF-e; no CT-e não é duplicidade, e aceitá-lo cancelava sem o fisco saber."""
        estado, _enviados = capturar
        estado["resposta"] = ret_evento("573", motivo="Rejeicao: codigo da NF-e", protocolo=None)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["aceito"], resposta.json()["duplicado"]) == (False, False)
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_recusa_nao_cancela_e_nao_consome_sequencia(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret_evento("574", protocolo=None)

        recusado = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert recusado.status_code == 200, recusado.text
        assert recusado.json()["aceito"] is False
        assert (await _documento(sessao_db)).cancelado_em is None

        estado["resposta"] = ret_evento()
        aceito = await cancelar(cliente, tenant_pronto["cabecalho"])
        assert (aceito.json()["sequencia"], aceito.json()["aceito"]) == (1, True)
        assert len(enviados) == 2
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "135")]

    async def test_cancelamento_e_sempre_sequencia_1_e_repetido_nao_retransmite(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        """Substitui `test_sequencia_incrementa`, que esperava `nSeqEvento = 2` no segundo cancelamento.

        O MOC CT-e 4.00 §6.2.1 O01 só permite `nSeqEvento = 1` para o cancelamento (rejeição 636); o teste
        antigo fixava o defeito (`max + 1`). O segundo pedido devolve o que está gravado, sem transmitir.
        """
        _estado, enviados = capturar
        primeira = await cancelar(cliente, tenant_pronto["cabecalho"])
        segunda = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert primeira.json()["sequencia"] == segunda.json()["sequencia"] == 1
        assert segunda.json() == {**primeira.json(), "duplicado": True}
        assert len(enviados) == 1
        assert len(await _eventos(sessao_db)) == 1

    async def test_queda_e_504_retentavel_e_a_repeticao_resolve(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = TimeoutError("sem resposta")

        caiu = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert caiu.status_code == 504, caiu.text
        assert caiu.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert caiu.json()["retryable"] is True
        assert (await _documento(sessao_db)).cancelado_em is None
        # A intenção ficou gravada antes do envio: desfecho desconhecido, não esquecido.
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, None)]

        estado["resposta"] = ret_evento(
            "631", motivo="Rejeicao: Duplicidade de evento", protocolo=None
        )
        repetido = await cancelar(cliente, tenant_pronto["cabecalho"])
        assert repetido.status_code == 200, repetido.text
        assert repetido.json()["aceito"] is True
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "631")]

    async def test_timeout_do_transporte_nao_cancela(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        from app.nfe.transporte import ErroTransporte

        estado, _enviados = capturar
        estado["resposta"] = ErroTransporte("timeout")

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 504, resposta.text
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_soap_fault_fica_sem_desfecho_como_a_queda(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b'<soap:Reason><soap:Text xml:lang="pt">falha interna</soap:Text></soap:Reason>'
            b"</soap:Fault></soap:Body></soap:Envelope>"
        )

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        # O Fault no evento não prova que ele ficou de fora: como a queda, desfecho desconhecido e retentável.
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert resposta.json()["retryable"] is True
        assert "desfecho desconhecido" in resposta.json()["detail"]
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_cancelamento_nao_segura_a_trava_na_rede(
        self, cliente, tenant_pronto, documento_cte, transporte_falso, sessao_db
    ) -> None:
        from app.core.idempotencia import identificador
        from app.db.models.tenant import Tenant
        from app.db.session import obter_sessionmaker
        from sqlalchemy import text

        tenant = (await sessao_db.execute(select(Tenant))).scalars().first()
        vistas: list[bool] = []

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            async with obter_sessionmaker()() as outra:
                obtida = (
                    await outra.execute(
                        text("select pg_try_advisory_xact_lock(:c)"),
                        {"c": identificador(tenant.id, f"evento:cte:{CHAVE}:110111")},
                    )
                ).scalar_one()
                await outra.rollback()
            vistas.append(bool(obtida))
            return ret_evento()

        transporte_falso["impl"] = impl
        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        assert vistas == [True]

    async def test_retorno_sem_prova_fica_guardado_na_tentativa_pendente(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento(motivo="x" * 300)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 504, resposta.text
        assert "respondeu 135" in resposta.json()["detail"]
        assert "não respondeu" not in resposta.json()["detail"]
        sessao_db.expire_all()
        [linha] = (await sessao_db.execute(select(NfeEvento))).scalars().all()
        assert linha.cstat is None and linha.proc_evento is None
        assert (linha.motivo or "").startswith("retorno do autorizador sem prova")
        assert "x" * 300 in (linha.motivo or "")

    async def test_duas_iguais_ao_mesmo_tempo_enviam_uma_vez_so(
        self, cliente, tenant_pronto, documento_cte, transporte_falso
    ) -> None:
        """Duas requisições iguais ao mesmo tempo: a segunda não envia (reserva), e a primeira conclui."""
        import asyncio

        entrou = asyncio.Event()
        liberar = asyncio.Event()
        chamadas: list[int] = []

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chamadas.append(1)
            if len(chamadas) > 1:  # um segundo envio é o defeito: não prende o teste
                return ret_evento()
            entrou.set()
            await liberar.wait()
            return ret_evento()

        transporte_falso["impl"] = impl
        primeira = asyncio.create_task(cancelar(cliente, tenant_pronto["cabecalho"]))
        await entrou.wait()
        segunda = await cancelar(cliente, tenant_pronto["cabecalho"])
        assert segunda.status_code == 409, segunda.text
        assert segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        liberar.set()
        assert (await primeira).status_code == 200
        assert chamadas == [1]

    async def test_retorno_de_outra_sequencia_e_504_e_nao_cancela(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento(sequencia=2)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 504, resposta.text
        assert "não corresponde" in resposta.json()["detail"]
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_cancelamento_com_cce_registrada_nao_e_enviado(
        self, cliente, tenant_pronto, documento_cte, capturar
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret_evento(tipo="110110")
        assert (await corrigir(cliente, tenant_pronto["cabecalho"])).status_code == 200

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "O14" in resposta.json()["detail"]
        assert len(enviados) == 1


def sem_campo(corpo: bytes, campo: str) -> bytes:
    """Tira um campo do `infEvento` do retorno, como o XSD permite (e o `tpAmb`, que a leitura tolera)."""
    return re.sub(rf"<{campo}>[^<]*</{campo}>".encode(), b"", corpo)


CAMPOS_DA_PROVA = ["tpAmb", "chCTe", "tpEvento", "nSeqEvento"]
TROCAS_DA_PROVA = [
    {"tp_amb": "1"},
    {"tipo": "110110"},
    {"sequencia": 2},
]


class TestProvaDoRetorno:
    """Para valer como prova, ambiente, chave, tipo e sequência têm de vir e bater; senão a tentativa fica
    pendente (como na queda de rede) e a repetição fecha. Rejeição sem os campos continua rejeição."""

    @pytest.mark.parametrize("campo", CAMPOS_DA_PROVA)
    async def test_aceite_sem_um_dos_quatro_campos_fica_pendente(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db, campo
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = sem_campo(ret_evento(), campo)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 504, resposta.text
        assert (await _documento(sessao_db)).cancelado_em is None
        [pendente] = await _eventos(sessao_db)
        assert (pendente.cstat, pendente.protocolo_evento, pendente.proc_evento) == (
            None,
            None,
            None,
        )
        estado["resposta"] = ret_evento()
        assert (await cancelar(cliente, tenant_pronto["cabecalho"])).status_code == 200

    @pytest.mark.parametrize("troca", [*TROCAS_DA_PROVA, {"chave": "9" * 44}])
    async def test_aceite_com_campo_trocado_fica_pendente(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db, troca
    ) -> None:
        estado, _enviados = capturar
        corpo = ret_evento(**{k: v for k, v in troca.items() if k != "chave"})
        if "chave" in troca:
            corpo = corpo.replace(CHAVE.encode(), troca["chave"].encode())
        estado["resposta"] = corpo

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 504, resposta.text
        assert (await _documento(sessao_db)).cancelado_em is None

    @pytest.mark.parametrize("campo", CAMPOS_DA_PROVA)
    async def test_631_sem_um_dos_quatro_campos_nao_e_aceite(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db, campo
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = sem_campo(
            ret_evento("631", motivo="Rejeicao: Duplicidade de evento", protocolo=None),
            campo,
        )

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 504, resposta.text
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_631_com_campo_trocado_nao_e_aceite(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento("631", protocolo=None, sequencia=2)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 504, resposta.text

    async def test_rejeicao_sem_os_campos_continua_rejeicao(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        corpo = ret_evento("574", protocolo=None)
        for campo in ("chCTe", "tpEvento", "nSeqEvento"):
            corpo = sem_campo(corpo, campo)
        estado["resposta"] = corpo

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["aceito"] is False
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "574")]


class TestRecusas:
    async def test_chave_de_outro_tenant_e_404(
        self, cliente, tenant_pronto, documento_cte, capturar
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        _estado, enviados = capturar
        outro = await tenant_com_escopo(cliente)
        resposta = await cancelar(cliente, outro["cabecalho"])
        assert resposta.status_code == 404, resposta.text
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
        assert enviados == []

    async def test_chave_inexistente_e_404(
        self, cliente, tenant_pronto, endpoint_evento, transporte_falso
    ) -> None:
        resposta = await cancelar(
            cliente,
            tenant_pronto["cabecalho"],
            chave="52261211222333000181570010000000011000000099",
        )
        assert resposta.status_code == 404

    @pytest.mark.parametrize(
        "chave",
        [
            CHAVE[:-1] + DIGITO_ARABE,  # ARABIC-INDIC DIGIT ONE: `\d` aceitava
            CHAVE[:-1] + DIGITO_LARGO,  # FULLWIDTH DIGIT ONE
            CHAVE[:-1],
            CHAVE[:-1] + "A",
        ],
        ids=["digito-arabe", "digito-largo", "43-digitos", "letra"],
    )
    async def test_chave_fora_de_44_digitos_ascii_e_422(
        self, cliente, tenant_pronto, documento_cte, capturar, chave: str
    ) -> None:
        _estado, enviados = capturar
        for rota, corpo in (
            ("cancelar", {"justificativa": JUSTIFICATIVA}),
            ("carta-correcao", {"correcoes": [CORRECAO]}),
        ):
            resposta = await cliente.post(
                f"/v1/transportes/cte/{chave}/{rota}",
                json=corpo,
                headers=tenant_pronto["cabecalho"],
            )
            assert resposta.status_code == 422, resposta.text
        assert enviados == []

    async def test_justificativa_curta_e_422(self, cliente, tenant_pronto, documento_cte) -> None:
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": "curta"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_sem_chave_e_401(self, cliente) -> None:
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar", json={"justificativa": JUSTIFICATIVA}
        )
        assert resposta.status_code == 401


class TestGuardasDoServico:
    """As recusas que o serviço aplica antes de chamar o autorizador."""

    async def test_documento_sem_protocolo_nao_recebe_evento(
        self, cliente, tenant_pronto, sessao_db, capturar
    ) -> None:
        from app.db.models.tenant import Tenant

        _estado, enviados = capturar
        tenant = (await sessao_db.execute(select(Tenant))).scalars().first()
        assert tenant is not None
        sessao_db.add(
            FiscalDocument(
                tenant_id=tenant.id,
                tipo_documento="cte",
                ambiente="homologacao",
                chave=CHAVE,
                codigo_status="100",
                xml_assinado=(
                    f'<CTe xmlns="{NS_CTE}"><infCte><emit><CNPJ>11222333000181</CNPJ></emit>'
                    "</infCte></CTe>"
                ),
            )
        )
        await sessao_db.commit()

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "protocolo" in resposta.json()["detail"]
        assert enviados == []

    async def test_construtor_recusando_vira_422(
        self, cliente, tenant_pronto, documento_cte, transporte_falso, monkeypatch
    ) -> None:
        """Dado que passa no Pydantic e explode no construtor é erro do cliente, não 500."""
        from app.cte import evento as construtor
        from app.cte import evento_servico

        def explode(**_kwargs):
            raise construtor.ErroEventoCTe("justificativa recusada pelo leiaute")

        monkeypatch.setattr(evento_servico.construtor, "montar_cancelamento", explode)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])
        assert resposta.status_code == 422, resposta.text
        assert "leiaute" in resposta.json()["detail"]

    async def test_circuito_aberto_e_504(
        self, cliente, tenant_pronto, documento_cte, transporte_falso, monkeypatch
    ) -> None:
        from app.core.circuit import CircuitoAberto
        from app.cte import evento_servico

        async def abre(*_args, **_kwargs):
            raise CircuitoAberto(30.0)

        monkeypatch.setattr(evento_servico, "executar", abre)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])
        assert resposta.status_code == 504, resposta.text
        assert "circuito aberto" in resposta.json()["detail"]


class TestGuardasDeAmbiente:
    async def test_sem_endpoint_de_evento_e_501(
        self, cliente, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        """Emitir tem endpoint, evento não: a recusa tem de apontar o que falta, não tentar a rede."""
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

        sessao_db.add(
            WebserviceSefaz(
                modelo="57",
                uf="GO",
                ambiente="2",
                servico=ServicoSefaz.CTE_RECEPCAO_SINC,
                url="https://cte-homologacao.svrs.rs.gov.br/ws/CTeRecepcaoSincV4/CTeRecepcaoSincV4.asmx",
                versao_layout="4.00",
                versao_soap="1.2",
                fonte_url="https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx",
                autorizador="SVRS",
            )
        )
        await sessao_db.commit()

        transporte_falso["resposta"] = RET_CTE_AUTORIZADO
        await _emitir_cte(cliente, tenant_pronto["cabecalho"])

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])
        assert resposta.status_code == 501, resposta.text
        assert "evento de CT-e" in resposta.json()["detail"]
        assert await _eventos(sessao_db) == []

    async def test_documento_sem_xml_assinado_nao_identifica_emitente(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        from app.db.models.tenant import Tenant

        tenant = (await sessao_db.execute(select(Tenant))).scalars().first()
        sessao_db.add(
            FiscalDocument(
                tenant_id=tenant.id,
                tipo_documento="cte",
                ambiente="homologacao",
                chave=CHAVE,
                protocolo="135260000000001",
                codigo_status="100",
            )
        )
        await sessao_db.commit()

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])
        assert resposta.status_code == 422, resposta.text
        assert "XML assinado" in resposta.json()["detail"]

    @pytest.mark.parametrize(
        "xml",
        ["", "   ", "<CTe", "nao e xml", '<!DOCTYPE a [<!ENTITY x "y">]><CTe/>'],
        ids=["vazio", "so-espaco", "truncado", "texto", "doctype"],
    )
    async def test_xml_gravado_ilegivel_e_erro_do_catalogo_e_nao_500(
        self, cliente, tenant_pronto, sessao_db, transporte_falso, xml: str
    ) -> None:
        from app.db.models.tenant import Tenant

        tenant = (await sessao_db.execute(select(Tenant))).scalars().first()
        sessao_db.add(
            FiscalDocument(
                tenant_id=tenant.id,
                tipo_documento="cte",
                ambiente="homologacao",
                chave=CHAVE,
                protocolo="135260000000001",
                codigo_status="100",
                xml_assinado=xml,
            )
        )
        await sessao_db.commit()

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "emitente" in resposta.json()["detail"]

    async def test_cte_sem_cnpj_no_xml(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        from app.db.models.tenant import Tenant

        tenant = (await sessao_db.execute(select(Tenant))).scalars().first()
        sessao_db.add(
            FiscalDocument(
                tenant_id=tenant.id,
                tipo_documento="cte",
                ambiente="homologacao",
                chave=CHAVE,
                protocolo="135260000000001",
                codigo_status="100",
                xml_assinado=f'<CTe xmlns="{NS_CTE}"/>',
            )
        )
        await sessao_db.commit()

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])
        assert resposta.status_code == 422, resposta.text
        assert "CNPJ" in resposta.json()["detail"]

    async def test_tenant_sem_certificado_nao_registra_evento(
        self, cliente, sessao_db, transporte_falso
    ) -> None:
        from uuid import UUID

        from tests.nfe_comum import tenant_com_escopo

        sem_certificado = await tenant_com_escopo(cliente)
        sessao_db.add(
            FiscalDocument(
                tenant_id=UUID(sem_certificado["tenant"]["id"]),
                tipo_documento="cte",
                ambiente="homologacao",
                chave=CHAVE,
                protocolo="135260000000001",
                codigo_status="100",
                xml_assinado=(
                    f'<CTe xmlns="{NS_CTE}"><infCte><emit>'
                    "<CNPJ>11222333000181</CNPJ></emit></infCte></CTe>"
                ),
            )
        )
        await sessao_db.commit()

        resposta = await cancelar(cliente, sem_certificado["cabecalho"])
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_dono_sem_certificado_ativo_e_422(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        from app.db.models.tenant import TenantCertificate
        from sqlalchemy import update

        _estado, enviados = capturar
        await sessao_db.execute(update(TenantCertificate).values(ativo=False))
        await sessao_db.commit()

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"
        assert enviados == []

    async def test_servico_recusa_cancelamento_sem_justificativa(self) -> None:
        """Guarda do serviço: chamada direta sem justificativa não chega ao banco."""
        from app.core.catalogo_erros import ErroDeCliente
        from app.cte.evento import TIPO_CANCELAMENTO
        from app.cte.evento_servico import registrar

        with pytest.raises(ErroDeCliente, match="justificativa"):
            await registrar(
                None,  # type: ignore[arg-type]
                tenant=None,  # type: ignore[arg-type]
                transporte=None,  # type: ignore[arg-type]
                chave=CHAVE,
                tipo_evento=TIPO_CANCELAMENTO,
                justificativa=None,
                ambiente=None,
            )

    async def test_servico_recusa_cce_sem_correcoes(self) -> None:
        from app.core.catalogo_erros import ErroDeCliente
        from app.cte.evento import TIPO_CARTA_CORRECAO
        from app.cte.evento_servico import registrar

        with pytest.raises(ErroDeCliente, match="correções"):
            await registrar(
                None,  # type: ignore[arg-type]
                tenant=None,  # type: ignore[arg-type]
                transporte=None,  # type: ignore[arg-type]
                chave=CHAVE,
                tipo_evento=TIPO_CARTA_CORRECAO,
                ambiente=None,
            )


class TestCartaCorrecao:
    async def test_registra_correcao_com_prova(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret_evento(tipo="110110")

        resposta = await corrigir(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert (corpo["tipo_evento"], corpo["sequencia"], corpo["aceito"]) == ("110110", 1, True)
        assert corpo["comprovado"] is True
        evento = evento_enviado(enviados[0]["corpo"])
        assert schema(SCHEMA_EVENTO).validate(evento)
        detalhe = evento.find(f".//{{{NS_CTE}}}detEvento")
        assert detalhe is not None
        assert schema(SCHEMA_DO_DETALHE["evCCeCTe"]).validate(
            etree.fromstring(etree.tostring(detalhe[0]))
        )
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_igual_a_ultima_registrada_nao_retransmite(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret_evento(tipo="110110")
        primeira = await corrigir(cliente, tenant_pronto["cabecalho"])
        segunda = await corrigir(cliente, tenant_pronto["cabecalho"])

        assert segunda.json() == {**primeira.json(), "duplicado": True}
        assert len(enviados) == 1
        assert len(await _eventos(sessao_db)) == 1

    async def test_conteudo_novo_sai_na_sequencia_seguinte(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret_evento(tipo="110110")
        await corrigir(cliente, tenant_pronto["cabecalho"])
        estado["resposta"] = ret_evento(tipo="110110", sequencia=2)

        segunda = await corrigir(
            cliente, tenant_pronto["cabecalho"], {**CORRECAO, "valor": "OUTRO TEXTO"}
        )

        assert segunda.status_code == 200, segunda.text
        assert segunda.json()["sequencia"] == 2
        assert evento_enviado(enviados[1]["corpo"]).findtext(f".//{{{NS_CTE}}}nSeqEvento") == "2"

    async def test_pendente_repetida_sai_na_mesma_sequencia(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = TimeoutError("sem resposta")
        assert (await corrigir(cliente, tenant_pronto["cabecalho"])).status_code == 504

        estado["resposta"] = ret_evento("631", tipo="110110", protocolo=None)
        repetida = await corrigir(cliente, tenant_pronto["cabecalho"])

        assert repetida.status_code == 200, repetida.text
        assert (repetida.json()["sequencia"], repetida.json()["aceito"]) == (1, True)
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "631")]

    async def test_631_sem_pendente_nossa_e_409_e_ocupa_a_sequencia(
        self, cliente, tenant_pronto, documento_cte, capturar
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret_evento("631", tipo="110110", protocolo=None)

        ocupada = await corrigir(cliente, tenant_pronto["cabecalho"])

        assert ocupada.status_code == 409, ocupada.text
        assert ocupada.json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO"
        estado["resposta"] = ret_evento(tipo="110110", sequencia=2)
        seguinte = await corrigir(
            cliente, tenant_pronto["cabecalho"], {**CORRECAO, "valor": "OUTRA"}
        )
        assert seguinte.json()["sequencia"] == 2

    async def test_cte_cancelado_nao_recebe_cce(
        self, cliente, tenant_pronto, documento_cte, capturar
    ) -> None:
        _estado, enviados = capturar
        assert (await cancelar(cliente, tenant_pronto["cabecalho"])).json()["aceito"] is True

        resposta = await corrigir(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "218" in resposta.json()["detail"]
        assert len(enviados) == 1

    async def test_fora_do_xsd_e_regra_leiaute_sem_gravar_nem_transmitir(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        """`nroItemAlterado` é de 01 a 99 no `evCCeCTe_v4.00.xsd` (MOC §6.4.1 O03)."""
        _estado, enviados = capturar

        resposta = await corrigir(cliente, tenant_pronto["cabecalho"], {**CORRECAO, "item": 100})

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert "evento do CT-e 4.00" in resposta.json()["detalhes"][0]["regra"]
        assert enviados == []
        assert await _eventos(sessao_db) == []

    async def test_sem_correcoes_e_422(self, cliente, tenant_pronto, documento_cte) -> None:
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/carta-correcao",
            json={"correcoes": []},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422


class TestRecusaDaRepeticao:
    """A recusa da repetição fala só dela: a tentativa sem resposta segue em dúvida, com o XML dela."""

    async def test_carta_de_correcao_sem_resposta_108_631_e_novo_pedido_e_um_evento_so(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        estado, enviados = capturar
        estado["resposta"] = TimeoutError("sem resposta")
        assert (await corrigir(cliente, cab)).status_code == 504
        [sem_resposta] = await _eventos(sessao_db)
        xml = sem_resposta.xml_evento

        estado["resposta"] = ret_evento(
            "108", tipo="110110", protocolo=None, motivo="Servico paralisado"
        )
        recusada = await corrigir(cliente, cab)
        # A v1 nunca devolve a dúvida com status de sucesso: 504, em todo modelo.
        assert recusada.status_code == 504, recusada.text
        corpo = recusada.json()
        assert (corpo["cstat"], corpo["motivo"]) == ("108", "Servico paralisado")
        assert (corpo["desfecho_pendente"], corpo["pode_ter_sido_processada"]) == (True, True)
        [linha] = await _eventos(sessao_db)
        assert (linha.sequencia, linha.cstat, linha.reservado_ate) == (1, None, None)
        assert linha.xml_evento == xml, "o que pode estar no autorizador é a primeira tentativa"

        estado["resposta"] = ret_evento("631", tipo="110110", protocolo=None)
        repetida = await corrigir(cliente, cab)
        assert repetida.status_code == 200, repetida.text
        assert (repetida.json()["aceito"], repetida.json()["duplicado"]) == (True, True)
        assert "desfecho_pendente" not in repetida.json()

        estado["resposta"] = ret_evento(tipo="110110", sequencia=2)
        assert (await corrigir(cliente, cab)).json()["sequencia"] == 1
        assert len(enviados) == 3, "depois do 631 da própria tentativa nada mais sai"
        assert [(e.sequencia, e.cstat, e.xml_evento) for e in await _eventos(sessao_db)] == [
            (1, "631", xml)
        ]

    async def test_cancelamento_recusado_na_repeticao_nao_cancela_nem_encerra_a_duvida(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        estado, _enviados = capturar
        estado["resposta"] = TimeoutError("sem resposta")
        assert (await cancelar(cliente, cab)).status_code == 504
        estado["resposta"] = ret_evento("108", protocolo=None)
        recusado = await cancelar(cliente, cab, justificativa="outro motivo, com tamanho bastante")
        assert recusado.status_code == 504 and recusado.json()["desfecho_pendente"] is True, (
            recusado.text
        )
        [linha] = await _eventos(sessao_db)
        assert linha.cstat is None and JUSTIFICATIVA in (linha.xml_evento or "")
        assert (await _documento(sessao_db)).cancelado_em is None

        estado["resposta"] = ret_evento("631", protocolo=None)
        assert (await cancelar(cliente, cab)).json()["aceito"] is True
        # O 631 não diz qual autorização foi cancelada: quem prova é o evento que a consulta lista.
        assert (await _documento(sessao_db)).cancelado_em is None

    async def test_circuito_aberto_devolve_a_linha_recusada_ao_que_era(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db, monkeypatch
    ) -> None:
        """Nada saiu: a linha recusada não vira dúvida, e o 631 seguinte segue sendo evento de outra origem."""
        from app.core.circuit import CircuitoAberto
        from app.cte import evento_servico

        cab = tenant_pronto["cabecalho"]
        estado, enviados = capturar
        estado["resposta"] = ret_evento("108", tipo="110110", protocolo=None)
        primeira = await corrigir(cliente, cab)
        assert "desfecho_pendente" not in primeira.json(), "não havia tentativa sem resposta"
        [recusada] = await _eventos(sessao_db)
        antes = (recusada.cstat, recusada.motivo, recusada.xml_evento)

        async def abre(*_args, **_kwargs):
            raise CircuitoAberto(30.0)

        with monkeypatch.context() as remendo:
            remendo.setattr(evento_servico, "executar", abre)
            assert (await corrigir(cliente, cab)).status_code == 504
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.motivo, linha.xml_evento) == antes
        assert linha.reservado_ate is None and len(enviados) == 1

        estado["resposta"] = ret_evento("631", tipo="110110", protocolo=None)
        assert (await corrigir(cliente, cab)).json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO"
        estado["resposta"] = ret_evento(tipo="110110", sequencia=2)
        seguinte = await corrigir(cliente, cab)
        assert (seguinte.json()["sequencia"], seguinte.json()["comprovado"]) == (2, True)

    async def test_primeira_tentativa_que_nao_saiu_nao_deixa_linha(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db, monkeypatch
    ) -> None:
        """Circuito aberto na linha nova: a intenção some, e a recusa seguinte é final."""
        from app.core.circuit import CircuitoAberto
        from app.cte import evento_servico

        async def abre(*_args, **_kwargs):
            raise CircuitoAberto(30.0)

        cab = tenant_pronto["cabecalho"]
        with monkeypatch.context() as remendo:
            remendo.setattr(evento_servico, "executar", abre)
            assert (await corrigir(cliente, cab)).status_code == 504
        assert await _eventos(sessao_db) == []
        estado, _enviados = capturar
        estado["resposta"] = ret_evento("108", tipo="110110", protocolo=None)
        assert "desfecho_pendente" not in (await corrigir(cliente, cab)).json()

    async def test_linha_recusada_reenviada_sem_resposta_vira_duvida(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        """O reenvio da linha recusada pode ter chegado: ela não volta a recusada, e o 631 seguinte é o dela."""
        cab = tenant_pronto["cabecalho"]
        estado, enviados = capturar
        estado["resposta"] = ret_evento("108", tipo="110110", protocolo=None)
        assert (await corrigir(cliente, cab)).json()["cstat"] == "108"
        estado["resposta"] = TimeoutError("sem resposta")
        assert (await corrigir(cliente, cab)).status_code == 504
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.motivo, linha.reservado_ate) == (None, None, None)
        estado["resposta"] = ret_evento("631", tipo="110110", protocolo=None)
        repetida = await corrigir(cliente, cab)
        assert (repetida.status_code, repetida.json()["aceito"]) == (200, True), repetida.text
        assert (await corrigir(cliente, cab)).json()["sequencia"] == 1
        assert len(enviados) == 3

    @pytest.mark.parametrize("da_primeira", ["108", "631"])
    async def test_resposta_de_quem_perdeu_a_reserva_nao_encerra_a_duvida_da_outra(
        self,
        cliente,
        tenant_pronto,
        documento_cte,
        transporte_falso,
        sessao_db,
        monkeypatch,
        da_primeira,
    ) -> None:
        """A primeira passa do prazo na rede; a segunda envia e fica sem resposta. A recusa da primeira não fala da
        segunda, e o 631 que ela recebe é o da segunda: um evento só, na sequência 1."""
        cab = tenant_pronto["cabecalho"]
        enviados, do_outro = outro_envio_no_meio(
            monkeypatch,
            transporte_falso,
            lambda: corrigir(cliente, cab),
            [
                ret_evento(da_primeira, tipo="110110", protocolo=None),
                TimeoutError("sem resposta"),
                ret_evento("631", tipo="110110", protocolo=None),
            ],
        )
        primeira = await corrigir(cliente, cab)
        assert do_outro[0].status_code == 504
        assert primeira.status_code == (504 if da_primeira == "108" else 200), primeira.text
        assert (primeira.json()["cstat"], primeira.json().get("desfecho_pendente", False)) == (
            da_primeira,
            da_primeira == "108",
        )
        assert (await corrigir(cliente, cab)).json()["aceito"] is True
        assert (await corrigir(cliente, cab)).json()["sequencia"] == 1
        assert len(enviados) == (3 if da_primeira == "108" else 2)
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "631")]

    async def test_631_de_outra_origem_gravado_antes_com_xml_nao_vira_aceite(
        self, cliente, tenant_pronto, documento_cte, capturar, sessao_db
    ) -> None:
        """A versão anterior deixava na linha o XML do pedido recusado com 409. A trilha diz que ele não foi aceito."""
        cab = tenant_pronto["cabecalho"]
        estado, enviados = capturar
        estado["resposta"] = ret_evento("631", tipo="110110", protocolo=None)
        assert (await corrigir(cliente, cab)).json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO"
        no = evento_enviado(enviados[0]["corpo"])
        etree.cleanup_namespaces(no)  # sem o prefixo do envelope, como ele foi gravado
        xml = etree.tostring(no, encoding="unicode")
        await sessao_db.execute(update(NfeEvento).values(xml_evento=xml))
        await sessao_db.commit()
        estado["resposta"] = ret_evento(tipo="110110", sequencia=2)
        seguinte = await corrigir(cliente, cab)
        assert (seguinte.json()["sequencia"], seguinte.json()["comprovado"]) == (2, True)
        assert (await corrigir(cliente, cab)).json()["sequencia"] == 2 and len(enviados) == 2
