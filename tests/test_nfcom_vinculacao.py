"""Vinculação do pagamento na NFCom: eventos 110300 e 110301 (NT NFCom 2026.001 v1.01 §3 e §4) pelo /v2.

Mesmo desenho da NF3e (claude/nf3e-1): tipos `vinculacao_pagamento` e `cancelamento_vinculacao` em
`/v2/nfcom/documentos/{ref}/eventos`, grupo validado no XSD oficial, sequência 1 a 999 por tipo, prova só do
retorno deste evento, idempotência por `idempotencia`, vigência pela data do `dhEvento`. Só o cancelamento (110111)
muda o estado da nota.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.core import servicos_soap
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from app.dfe_servicos import vinculacao
from app.nfcom import evento
from app.nfe.soap import desenvelopar
from lxml import etree
from sqlalchemy import select

from tests import nfcom_comum as c
from tests.test_nfcom_v2 import _emitir, pedido
from tests.verificacao_xmldsig import erros_xsd

PAGAMENTO = {
    "nPag": "1",
    "idTransacao": "PIX0001",
    "tpMeioPgto": "17",
    "CNPJReceb": "11222333000181",
    "CNPJBasePSP": "00000000",
}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfcom(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


async def _autorizada(cliente, tenant, **extra) -> str:
    corpo = pedido(**extra)
    resposta = await _emitir(cliente, tenant, corpo)
    assert resposta.json()["estado"] == "autorizado", resposta.text
    return f"/v2/nfcom/documentos/{corpo['referencia']}"


async def _evento(cliente, tenant, rota: str, tipo: str, idempotencia: str, dados: dict):
    return await cliente.post(
        f"{rota}/eventos",
        json={"tipo": tipo, "idempotencia": idempotencia, "dados": dados},
        headers=tenant["cabecalho"],
    )


async def _eventos_gravados(tipo: str) -> list[NfeEvento]:
    async with obter_sessionmaker()() as outra:
        return list(
            (
                await outra.scalars(
                    select(NfeEvento)
                    .where(NfeEvento.tipo_evento == tipo)
                    .order_by(NfeEvento.sequencia)
                )
            ).all()
        )


async def _unico(modelo):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo))).one()


class TestSimulacao:
    async def test_vinculacao_e_cancelamento_dela_com_prova_e_sequencia_por_tipo(
        self, cliente, tenant
    ) -> None:
        rota = await _autorizada(cliente, tenant)

        primeira = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "v" * 32, PAGAMENTO)
        segunda = await _evento(
            cliente,
            tenant,
            rota,
            "vinculacao_pagamento",
            "w" * 32,
            {**PAGAMENTO, "idTransacao": "BOLETO02", "tpMeioPgto": "15"},
        )
        repetida = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "v" * 32, PAGAMENTO)

        assert primeira.status_code == 201, primeira.text
        assert primeira.json()["estado"] == "registrado"
        assert primeira.json()["prova_evento"]["tpEvento"] == "110300"
        assert (primeira.json()["sequencia"], segunda.json()["sequencia"]) == (1, 2)
        assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
        xml = await cliente.get(
            f"{rota}/eventos/vinculacao_pagamento/1/xml", headers=tenant["cabecalho"]
        )
        assert erros_xsd(xml.content, "nfcom-1.00/procEventoNFCom_v1.00.xsd") == []
        det = etree.fromstring(xml.content).find(f".//{{{c.NS}}}evVincPgto")
        assert erros_xsd(etree.tostring(det), "nfcom-1.00/evVincPgto_v1.00.xsd") == []
        assert det.find(f"{{{c.NS}}}pgto").attrib["idTransacao"] == "PIX0001"

        cancelada = await _evento(
            cliente,
            tenant,
            rota,
            "cancelamento_vinculacao",
            "x" * 32,
            {"idempotencia_vinculacao": "v" * 32},
        )

        assert cancelada.status_code == 201, cancelada.text
        assert (cancelada.json()["estado"], cancelada.json()["sequencia"]) == ("registrado", 1)
        vinculacoes = await _eventos_gravados(evento.TIPO_VINCULACAO)
        proc = (await _eventos_gravados(evento.TIPO_CANCELAMENTO_VINCULACAO))[0].proc_evento
        cancelamento = etree.fromstring(proc.encode()).find(f".//{{{c.NS}}}evCancVincPgto")
        assert cancelamento.findtext(f"{{{c.NS}}}nProtVincPgto") == vinculacoes[0].protocolo_evento
        # Só o 110111 muda a situação da nota.
        assert (await cliente.get(rota, headers=tenant["cabecalho"])).json()["estado"] == (
            "autorizado"
        )

    async def test_cancelar_vinculacao_que_nao_foi_registrada_e_409(self, cliente, tenant) -> None:
        rota = await _autorizada(cliente, tenant)

        resposta = await _evento(
            cliente,
            tenant,
            rota,
            "cancelamento_vinculacao",
            "x" * 32,
            {"idempotencia_vinculacao": "n" * 32},
        )

        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert await _eventos_gravados(evento.TIPO_CANCELAMENTO_VINCULACAO) == []

    @pytest.mark.parametrize(
        ("tipo", "dados", "trecho", "codigo"),
        [
            ("vinculacao_pagamento", {**PAGAMENTO, "extra": "x"}, "não aceita", "PEDIDO_INVALIDO"),
            ("vinculacao_pagamento", {"idTransacao": "X1"}, "sem", "PEDIDO_INVALIDO"),
            # L11 (1001) é regra da NT: REGRA_LEIAUTE, como na v1 e na NFAg e na NFGás.
            (
                "vinculacao_pagamento",
                {**PAGAMENTO, "CNPJReceb": "11222333000180"},
                "1001",
                "REGRA_LEIAUTE",
            ),
            ("cancelamento_vinculacao", {}, "sem", "PEDIDO_INVALIDO"),
            ("cancelamento", {"justificativa": "curta"}, "justificativa", "PEDIDO_INVALIDO"),
        ],
        ids=["chave-a-mais", "faltando", "cnpj-invalido", "sem-elo", "cancelamento-curto"],
    )
    async def test_dados_do_evento_conferidos_antes_de_tudo(
        self, cliente, tenant, tipo, dados, trecho, codigo
    ) -> None:
        rota = await _autorizada(cliente, tenant)

        resposta = await _evento(cliente, tenant, rota, tipo, "y" * 32, dados)

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == codigo
        assert trecho in resposta.json()["detail"]

    async def test_antes_da_vigencia_e_recusado_sem_ir_a_rede(
        self, cliente, tenant, monkeypatch
    ) -> None:
        rota = await _autorizada(cliente, tenant)

        class Antes(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 4, 5, 12, 0, tzinfo=UTC)

        monkeypatch.setattr(vinculacao, "datetime", Antes)
        resposta = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "v" * 32, PAGAMENTO)

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert "06/04/2026" in resposta.json()["detail"]
        assert await _eventos_gravados(evento.TIPO_VINCULACAO) == []

    async def test_nota_cancelada_nao_recebe_vinculacao(self, cliente, tenant) -> None:
        rota = await _autorizada(cliente, tenant)
        cancelada = await _evento(
            cliente,
            tenant,
            rota,
            "cancelamento",
            "k" * 32,
            {"justificativa": "erro de faturamento"},
        )
        assert cancelada.json()["estado"] == "registrado", cancelada.text

        resposta = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "v" * 32, PAGAMENTO)

        assert resposta.status_code == 409
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"

    async def test_cancelada_por_fora_do_v2_e_recusada_pelo_servico(
        self, cliente, tenant, sessao_db
    ) -> None:
        """L04 (218): o /v2 ainda diz autorizado, mas a NFCom foi cancelada (pela v1 ou pela consulta)."""
        from sqlalchemy import update

        rota = await _autorizada(cliente, tenant)
        await sessao_db.execute(update(FiscalDocument).values(cancelado_em=datetime.now(UTC)))
        await sessao_db.commit()

        resposta = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "v" * 32, PAGAMENTO)

        assert resposta.status_code == 409, resposta.text
        assert "L04" in resposta.json()["detail"]


class TestHomologacao:
    async def _autorizada(self, cliente, tenant, transporte_falso) -> str:
        async def autoriza(*, url, corpo, timeout_s):
            return c.ret_nfcom(c.chave_do_envio(corpo))

        transporte_falso["impl"] = autoriza
        return await _autorizada(cliente, tenant, ambiente="homologacao")

    async def test_rejeicao_ocupa_a_sequencia_e_o_pedido_novo_sai_na_seguinte(
        self, cliente, tenant, transporte_falso
    ) -> None:
        rota = await self._autorizada(cliente, tenant, transporte_falso)
        chave = (await _unico(FiscalDocument)).chave

        async def rejeita(*, url, corpo, timeout_s):
            return c.ret_evento(chave, cstat="1003", protocolo=None, tpEvento="110300")

        transporte_falso["impl"] = rejeita
        rejeitada = await _evento(
            cliente, tenant, rota, "vinculacao_pagamento", "r" * 32, PAGAMENTO
        )

        assert rejeitada.json()["estado"] == "rejeitado", rejeitada.text
        assert rejeitada.json()["rejeicao"]["cStat"] == "1003"

        async def registra(*, url, corpo, timeout_s):
            return c.ret_evento(chave, tpEvento="110300", nSeqEvento="2")

        transporte_falso["impl"] = registra
        nova = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "s" * 32, PAGAMENTO)

        assert (nova.json()["estado"], nova.json()["sequencia"]) == ("registrado", 2), nova.text

    async def test_retorno_de_outra_sequencia_nao_e_gravado(
        self, cliente, tenant, transporte_falso
    ) -> None:
        rota = await self._autorizada(cliente, tenant, transporte_falso)
        chave = (await _unico(FiscalDocument)).chave

        async def outra(*, url, corpo, timeout_s):
            return c.ret_evento(chave, tpEvento="110300", nSeqEvento="7")

        transporte_falso["impl"] = outra
        resposta = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "o" * 32, PAGAMENTO)

        assert resposta.status_code == 504, resposta.text
        assert (await _eventos_gravados(evento.TIPO_VINCULACAO))[0].cstat is None

    async def test_queda_reenvia_o_mesmo_evento_e_631_so_vale_com_o_evento_assinado_aqui(
        self, cliente, tenant, transporte_falso
    ) -> None:
        rota = await self._autorizada(cliente, tenant, transporte_falso)
        chave = (await _unico(FiscalDocument)).chave
        enviados: list[bytes] = []

        async def cai(*, url, corpo, timeout_s):
            enviados.append(corpo)
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        assert (
            await _evento(cliente, tenant, rota, "vinculacao_pagamento", "q" * 32, PAGAMENTO)
        ).status_code == 504

        async def duplicado(*, url, corpo, timeout_s):
            enviados.append(corpo)
            return c.ret_evento(chave, cstat="631", protocolo=None, tpEvento="110300")

        transporte_falso["impl"] = duplicado
        incerto = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "q" * 32, PAGAMENTO)

        assert incerto.json()["estado"] == "situacao_incerta", incerto.text
        assert _assinado(enviados[0]) == _assinado(enviados[1]), (
            "a repetição reenvia o mesmo evento"
        )

        gravado = (await _eventos_gravados(evento.TIPO_VINCULACAO))[0]
        retorno = desenvelopar(
            c.ret_evento(chave, tpEvento="110300"), servicos_soap.NFCOM_RECEPCAO_EVENTO
        )
        nosso = evento.montar_proc(gravado.xml_evento.encode(), retorno).decode().split("?>", 1)[1]
        alheio = nosso.replace(
            etree.fromstring(gravado.xml_evento.encode()).findtext(".//{*}SignatureValue"),
            "b3V0cmEgYXNzaW5hdHVyYQ==",
        )

        async def consulta(eventos: str):
            async def responder(*, url, corpo, timeout_s):
                enviados.append(corpo)
                return c.ret_cons_sit(chave, eventos=eventos)

            transporte_falso["impl"] = responder
            return await _evento(cliente, tenant, rota, "vinculacao_pagamento", "q" * 32, PAGAMENTO)

        # Evento de outra origem na mesma sequência (outra assinatura), o de outra sequência e um fora do XSD:
        # nenhum é a prova deste.
        outra_sequencia = nosso.replace("<nSeqEvento>1</nSeqEvento>", "<nSeqEvento>2</nSeqEvento>")
        fora_do_xsd = nosso.replace("<xEvento>Cancelamento</xEvento>", "<xEvento>X</xEvento>")
        assert (await consulta(alheio + outra_sequencia + fora_do_xsd)).json()[
            "estado"
        ] == "situacao_incerta"
        registrado = await consulta(nosso)

        assert registrado.json()["estado"] == "registrado", registrado.text
        assert registrado.json()["prova_evento"]["nProt"] == c.PROTOCOLO_EVENTO
        assert sum(b"eventoNFCom" in corpo and b"consSit" not in corpo for corpo in enviados) == 2


def _assinado(corpo: bytes) -> bytes:
    no = etree.fromstring(corpo).find(f".//{{{c.NS}}}eventoNFCom")
    return etree.tostring(no, method="c14n")


async def test_documento_v2_continua_autorizado_depois_das_vinculacoes(cliente, tenant) -> None:
    rota = await _autorizada(cliente, tenant)
    await _evento(cliente, tenant, rota, "vinculacao_pagamento", "v" * 32, PAGAMENTO)

    assert (await _unico(DocumentoV2)).estado == "autorizado"


async def test_limite_de_999_eventos_por_tipo(cliente, tenant, sessao_db) -> None:
    rota = await _autorizada(cliente, tenant)
    documento = await _unico(FiscalDocument)
    sessao_db.add(
        NfeEvento(
            tenant_id=documento.tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento=evento.TIPO_VINCULACAO,
            sequencia=evento.SEQUENCIA_MAXIMA,
            cstat="1003",
        )
    )
    await sessao_db.commit()

    resposta = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "v" * 32, PAGAMENTO)

    assert resposta.status_code == 409, resposta.text
    assert "999" in resposta.json()["detail"]


class TestProvaGravadaPorOutraRequisicao:
    """A trava do pedido cai no commit da intenção: outra requisição do mesmo pedido pode gravar a prova enquanto
    esta espera a rede (ou antes da repetição). A prova gravada vale; nada é trocado."""

    async def _preparar(self, cliente, tenant, transporte_falso):
        async def autoriza(*, url, corpo, timeout_s):
            return c.ret_nfcom(c.chave_do_envio(corpo))

        transporte_falso["impl"] = autoriza
        rota = await _autorizada(cliente, tenant, ambiente="homologacao")
        return rota, (await _unico(FiscalDocument)).chave

    async def _gravar_prova(self, chave: str) -> None:
        from tests.disputa import gravar

        intencao = (await _eventos_gravados(evento.TIPO_VINCULACAO))[0]
        retorno = desenvelopar(
            c.ret_evento(chave, tpEvento="110300"), servicos_soap.NFCOM_RECEPCAO_EVENTO
        )
        await gravar(
            intencao.id,
            NfeEvento,
            cstat="135",
            protocolo_evento=c.PROTOCOLO_EVENTO,
            proc_evento=evento.montar_proc(intencao.xml_evento.encode(), retorno).decode(),
        )

    async def test_durante_a_rede(self, cliente, tenant, transporte_falso) -> None:
        rota, chave = await self._preparar(cliente, tenant, transporte_falso)

        async def outra_grava(*, url, corpo, timeout_s):
            await self._gravar_prova(chave)
            return c.ret_evento(chave, cstat="631", protocolo=None, tpEvento="110300")

        transporte_falso["impl"] = outra_grava
        resposta = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "p" * 32, PAGAMENTO)

        assert resposta.json()["estado"] == "registrado", resposta.text
        assert (await _eventos_gravados(evento.TIPO_VINCULACAO))[0].cstat == "135"

    async def test_antes_da_repeticao(self, cliente, tenant, transporte_falso) -> None:
        rota, chave = await self._preparar(cliente, tenant, transporte_falso)
        enviados: list[bytes] = []

        async def cai(*, url, corpo, timeout_s):
            enviados.append(corpo)
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        assert (
            await _evento(cliente, tenant, rota, "vinculacao_pagamento", "p" * 32, PAGAMENTO)
        ).status_code == 504
        await self._gravar_prova(chave)

        repetido = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "p" * 32, PAGAMENTO)

        assert repetido.json()["estado"] == "registrado", repetido.text
        assert len(enviados) == 1, "com a prova gravada, a repetição não vai à rede"


@pytest.mark.parametrize("campo", ["chNFCom", "tpEvento", "nSeqEvento"])
async def test_aceite_sem_chave_tipo_ou_sequencia_nao_e_prova_da_vinculacao(
    cliente, tenant, transporte_falso, campo
) -> None:
    """O `TRetEvento` deixa os três opcionais: o 135 sem um deles não diz de qual evento fala. A tentativa fica
    pendente (504) e o desfecho sai da consulta, não do retorno."""
    import re

    async def autoriza(*, url, corpo, timeout_s):
        return c.ret_nfcom(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    rota = await _autorizada(cliente, tenant, ambiente="homologacao")
    chave = (await _unico(FiscalDocument)).chave

    async def incompleto(*, url, corpo, timeout_s):
        bruto = c.ret_evento(chave, tpEvento="110300")
        return re.sub(rf"<{campo}>[^<]*</{campo}>".encode(), b"", bruto)

    transporte_falso["impl"] = incompleto
    resposta = await _evento(cliente, tenant, rota, "vinculacao_pagamento", "i" * 32, PAGAMENTO)

    assert resposta.status_code == 504, resposta.text
    gravado = (await _eventos_gravados(evento.TIPO_VINCULACAO))[0]
    assert gravado.cstat is None and gravado.proc_evento is None
