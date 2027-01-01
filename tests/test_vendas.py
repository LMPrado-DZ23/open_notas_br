"""Venda/pedido → documento e gatilho idempotente (V7 §10.2, ADR 0016).

Prova, pela rota real e PostgreSQL real, com a SEFAZ simulada em processo (nada sai da máquina):

1. o modelo (NF-e, NFC-e ou NFS-e) sai **só** da regra que o tenant gravou — trocar a regra troca o documento
   para a mesma venda; sem regra, a venda espera;
2. o gatilho "pagamento confirmado" emite pelo caminho de emissão que já existe;
3. a venda é idempotente por escopo e payload: repetir não gera segundo documento nem gasta segundo número,
   inclusive com requisições simultâneas; corpo diferente na mesma referência é 409;
4. falha antes de gravar o documento desfaz a venda inteira (nada pela metade).
"""

from __future__ import annotations

import asyncio
import copy
import uuid

import pytest
from app.contrato_v2 import vendas
from app.contrato_v2.pedido import hash_canonico
from app.core.auditoria_cadeia import resumo_do_chamador
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.vendas import Venda
from app.nfe import numeracao
from pydantic import ValidationError
from sqlalchemy import func, select, update

from tests.consumidor_comum import (
    CORPO_NFSE,
    criar_consumidor,
    criar_tenant,
    ligar_admin,
    preparar_emissao_nfse,
    vincular,
)
from tests.contrato_v2_comum import pedido, referencia
from tests.nfe_comum import tenant_com_escopo
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_numeracao_nfe import CNPJ

NFCE = {
    "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
    "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
}


def _condicao(campo: str, valor: object, operador: str = "igual") -> dict:
    return {"campo": campo, "operador": operador, "valor": valor}


REGRA_NFSE = {
    "nome": "servico vira NFS-e no pagamento",
    "gatilho": "pagamento_confirmado",
    "condicoes": [_condicao("natureza", "servico")],
    "acao": "emitir_nfse",
}
REGRA_BALCAO = {
    "nome": "balcao vira NFC-e na hora",
    "gatilho": "venda_registrada",
    "condicoes": [
        _condicao("natureza", "mercadoria"),
        _condicao("consumidor_final", True),
        _condicao("presencial", True),
    ],
    "acao": "emitir_nfce",
}
REGRA_NFE_PAGAMENTO = {
    "nome": "mercadoria vira NF-e no pagamento",
    "gatilho": "pagamento_confirmado",
    "condicoes": [_condicao("natureza", "mercadoria")],
    "acao": "emitir_nfe",
}


def venda(
    *,
    natureza: str = "mercadoria",
    consumidor_final: bool = True,
    presencial: bool = True,
    valor: int = 10000,
    mercadoria: bool = True,
    nfce: bool = True,
    servico: bool = False,
) -> dict:
    corpo: dict = {
        "referencia": referencia(),
        "natureza": natureza,
        "consumidor_final": consumidor_final,
        "presencial": presencial,
        "uf_destino": "GO",
        "valor_total_cents": valor,
    }
    if mercadoria:
        documento = pedido()
        documento.pop("referencia")
        corpo["mercadoria"] = documento
    if nfce:
        corpo["nfce"] = dict(NFCE)
    if servico:
        corpo["servico"] = dict(CORPO_NFSE)
    return corpo


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.obter("simulador:autorizacao").resetar()


async def _regras(cliente, cab: dict, *regras: dict) -> dict:
    resposta = await cliente.put(
        "/v1/me/regras-documento", json={"regras": list(regras)}, headers=cab
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def _registrar(cliente, cab: dict, corpo: dict):
    return await cliente.post(
        "/v2/vendas", json=corpo, headers={**cab, "Idempotency-Key": corpo["referencia"]}
    )


async def _pagar(cliente, cab: dict, ref: str):
    return await cliente.post(f"/v2/vendas/{ref}/pagamento-confirmado", headers=cab)


async def _contar(sessao_db, modelo, **filtros) -> int:
    sessao_db.expire_all()
    consulta = select(func.count()).select_from(modelo)
    for campo, valor in filtros.items():
        consulta = consulta.where(getattr(modelo, campo) == valor)
    return int(await sessao_db.scalar(consulta))


def _tenant_id(tenant_pronto) -> uuid.UUID:
    return uuid.UUID(tenant_pronto["tenant"]["id"])


# ------------------------------------------------------------------------------- regras configuráveis


class TestRegras:
    async def test_grava_le_e_versiona_em_ordem(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        vazio = await cliente.get("/v1/me/regras-documento", headers=cab)
        assert vazio.json() == {"versao": 0, "regras": [], "atualizado_em": None}
        primeira = await _regras(cliente, cab, REGRA_NFSE, REGRA_BALCAO)
        assert primeira["versao"] == 1
        assert [r["nome"] for r in primeira["regras"]] == [REGRA_NFSE["nome"], REGRA_BALCAO["nome"]]
        segunda = await _regras(cliente, cab, REGRA_BALCAO)
        assert segunda["versao"] == 2 and len(segunda["regras"]) == 1
        lida = (await cliente.get("/v1/me/regras-documento", headers=cab)).json()
        assert lida["versao"] == 2 and lida["regras"] == segunda["regras"]

    async def test_trilha_guarda_versao_anterior_nova_e_hash_do_conteudo(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        primeira = await _regras(cliente, cab, REGRA_NFSE, REGRA_BALCAO)
        await _regras(cliente, cab, REGRA_BALCAO)
        sessao_db.expire_all()
        trilha = (
            await sessao_db.execute(
                select(AuditoriaEvento.recurso_id, AuditoriaEvento.resultado)
                .where(AuditoriaEvento.acao == "regras_documento.gravar")
                .order_by(AuditoriaEvento.criado_em)
            )
        ).all()
        resumo = hash_canonico({"regras": primeira["regras"]})[:16]
        assert trilha == [
            ("v0->v1", f"2 regras sha256:{resumo}"),
            ("v1->v2", trilha[1][1]),
        ]
        assert trilha[1][1].startswith("1 regras sha256:") and trilha[1][1] != trilha[0][1]

    @pytest.mark.parametrize(
        "condicao",
        [
            _condicao("consumidor_final", "sim"),
            _condicao("consumidor_final", 1),
            _condicao("natureza", "produto"),
            _condicao("uf_destino", "XX"),
            _condicao("valor_total_cents", -1),
            _condicao("valor_total_cents", True),
            _condicao("presencial", True, "maior_ou_igual"),
        ],
    )
    async def test_condicao_incoerente_e_recusada_ao_gravar(
        self, cliente, tenant_pronto, condicao
    ) -> None:
        regra = {**REGRA_BALCAO, "condicoes": [condicao]}
        resposta = await cliente.put(
            "/v1/me/regras-documento", json={"regras": [regra]}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422, resposta.text
        lida = await cliente.get("/v1/me/regras-documento", headers=tenant_pronto["cabecalho"])
        assert lida.json()["versao"] == 0

    def test_operadores_de_ordem_e_diferenca(self) -> None:
        regras = [
            {
                "nome": "grande",
                "gatilho": "venda_registrada",
                "condicoes": [_condicao("valor_total_cents", 500000, "maior_ou_igual")],
                "acao": "emitir_nfe",
            },
            {
                "nome": "pequena fora de GO",
                "gatilho": "venda_registrada",
                "condicoes": [
                    _condicao("valor_total_cents", 500000, "menor_que"),
                    _condicao("uf_destino", "GO", "diferente"),
                ],
                "acao": "emitir_nfce",
            },
        ]
        base = {
            "natureza": "mercadoria",
            "consumidor_final": True,
            "presencial": True,
            "uf_destino": "GO",
        }
        assert (
            vendas.decidir(regras, "venda_registrada", {**base, "valor_total_cents": 500000})[0]
            == 1
        )
        assert vendas.decidir(
            regras, "venda_registrada", {**base, "valor_total_cents": 1, "uf_destino": "SP"}
        ) == (2, regras[1])
        assert vendas.decidir(regras, "venda_registrada", {**base, "valor_total_cents": 1}) is None
        assert (
            vendas.decidir(regras, "pagamento_confirmado", {**base, "valor_total_cents": 1}) is None
        )


# ------------------------------------------------------------------------------- decisão pela regra


class TestDecisao:
    async def test_regra_de_balcao_emite_nfce_na_hora(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        await _regras(cliente, cab, REGRA_NFSE, REGRA_BALCAO, REGRA_NFE_PAGAMENTO)
        corpo = venda()
        resposta = await _registrar(cliente, cab, corpo)
        assert resposta.status_code == 201, resposta.text
        saida = resposta.json()
        assert saida["estado"] == "documento_solicitado" and saida["gatilho"] == "venda_registrada"
        assert saida["regra"]["posicao"] == 2 and saida["regra"]["acao"] == "emitir_nfce"
        assert saida["regras_versao"] == 1
        documento = saida["documento"]
        assert documento["modelo"] == "nfce" and documento["estado"] == "autorizado"
        assert documento["referencia"] == corpo["referencia"] and documento["chave"][20:22] == "65"
        assert documento["numero"] == 1 and documento["serie"] == 1

    async def test_nota_lida_como_rejeitada_com_120_aparece_incerta_na_venda(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        """A venda mostra o mesmo estado que a leitura da nota (`estado_vigente`)."""
        cab = tenant_pronto["cabecalho"]
        await _regras(cliente, cab, REGRA_BALCAO)
        corpo = venda()
        assert (await _registrar(cliente, cab, corpo)).status_code == 201
        await sessao_db.execute(
            update(DocumentoV2).values(estado="rejeitado", rejeicao={"cStat": "120"})
        )
        await sessao_db.commit()
        lida = await cliente.get(f"/v2/vendas/{corpo['referencia']}", headers=cab)
        assert lida.json()["documento"]["estado"] == "situacao_incerta", lida.text

    async def test_mesma_regra_com_venda_nao_presencial_espera_o_pagamento_e_vira_nfe(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _regras(cliente, cab, REGRA_NFSE, REGRA_BALCAO, REGRA_NFE_PAGAMENTO)
        corpo = venda(presencial=False)
        registrada = await _registrar(cliente, cab, corpo)
        assert registrada.status_code == 201
        assert registrada.json()["estado"] == "aguardando_gatilho"
        assert registrada.json()["documento"] is None
        tenant_id = _tenant_id(tenant_pronto)
        assert await _contar(sessao_db, DocumentoV2, tenant_id=tenant_id) == 0
        assert (
            await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2", modelo=55)
            == 1
        ), "esperar o pagamento não pode reservar número"

        paga = await _pagar(cliente, cab, corpo["referencia"])
        assert paga.status_code == 200, paga.text
        saida = paga.json()
        assert (
            saida["estado"] == "documento_solicitado" and saida["gatilho"] == "pagamento_confirmado"
        )
        assert saida["regra"]["posicao"] == 3 and saida["pagamento_confirmado_em"]
        assert (
            saida["documento"]["modelo"] == "nfe" and saida["documento"]["estado"] == "autorizado"
        )
        assert saida["documento"]["chave"][20:22] == "55"

        consultada = await cliente.get(f"/v2/vendas/{corpo['referencia']}", headers=cab)
        assert consultada.json()["documento"] == saida["documento"]

    async def test_trocar_a_regra_troca_o_documento_da_mesma_venda(
        self, cliente, tenant_pronto
    ) -> None:
        """Sem regra por consumidor nem padrão escondido: a mesma venda vira NF-e ou NFC-e pela regra."""
        cab = tenant_pronto["cabecalho"]
        para_nfe = {**REGRA_BALCAO, "acao": "emitir_nfe"}
        await _regras(cliente, cab, para_nfe)
        primeira = (await _registrar(cliente, cab, venda())).json()
        await _regras(cliente, cab, REGRA_BALCAO)
        segunda = (await _registrar(cliente, cab, venda())).json()
        assert primeira["documento"]["modelo"] == "nfe"
        assert segunda["documento"]["modelo"] == "nfce"
        assert (primeira["regras_versao"], segunda["regras_versao"]) == (1, 2)

    async def test_servico_vira_nfse_pela_emissao_existente(self, cliente, sessao_db) -> None:
        dados = await tenant_com_escopo(cliente)
        cab = dados["cabecalho"]
        await preparar_emissao_nfse(cliente, cab)
        await _regras(cliente, cab, REGRA_NFSE)
        corpo = venda(natureza="servico", mercadoria=False, nfce=False, servico=True)
        assert (await _registrar(cliente, cab, corpo)).json()["estado"] == "aguardando_gatilho"

        paga = await _pagar(cliente, cab, corpo["referencia"])
        assert paga.status_code == 200, paga.text
        documento = paga.json()["documento"]
        assert documento["modelo"] == "nfse"
        assert documento["referencia"] == f"venda:{corpo['referencia']}"
        assert documento["estado"] == StatusFatura.AUTORIZADA.value and documento["chave"]
        # O id das rotas /v1/emissoes: sem ele, PDF e cancelamento exigiriam procurar na listagem.
        consultada = await cliente.get(f"/v1/emissoes/{documento['invoice_id']}", headers=cab)
        assert consultada.json()["idempotency_key"] == documento["referencia"]
        # Não optante sem os tributos aproximados: a venda avisa como a NFS-e, na emissão e na consulta.
        assert [a["codigo"] for a in documento["avisos"]] == ["TRIBUTOS_APROXIMADOS_NAO_INFORMADOS"]
        lida = await cliente.get(f"/v2/vendas/{corpo['referencia']}", headers=cab)
        assert lida.json()["documento"] == documento
        de_novo = await _pagar(cliente, cab, corpo["referencia"])
        assert de_novo.json()["ja_existia"] is True and de_novo.json()["documento"] == documento
        tenant_id = uuid.UUID(dados["tenant"]["id"])
        assert await _contar(sessao_db, Invoice, tenant_id=tenant_id) == 1

    async def test_sem_regra_a_venda_espera_e_a_regra_nova_vale_no_proximo_gatilho(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        corpo = venda(presencial=False)
        await _registrar(cliente, cab, corpo)
        primeira = (await _pagar(cliente, cab, corpo["referencia"])).json()
        assert primeira["estado"] == "sem_regra" and primeira["documento"] is None
        segunda = (await _pagar(cliente, cab, corpo["referencia"])).json()
        assert segunda["estado"] == "sem_regra"
        assert segunda["pagamento_confirmado_em"] == primeira["pagamento_confirmado_em"]
        assert await _contar(sessao_db, DocumentoV2, tenant_id=_tenant_id(tenant_pronto)) == 0

        await _regras(cliente, cab, REGRA_NFE_PAGAMENTO)
        terceira = (await _pagar(cliente, cab, corpo["referencia"])).json()
        assert terceira["estado"] == "documento_solicitado"
        assert terceira["documento"]["modelo"] == "nfe"


# ------------------------------------------------------------------------------- idempotência


class TestIdempotencia:
    async def test_mesma_venda_devolve_o_mesmo_documento_sem_gastar_numero(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _regras(cliente, cab, REGRA_BALCAO)
        corpo = venda()
        primeira = await _registrar(cliente, cab, corpo)
        repetida = await _registrar(cliente, cab, copy.deepcopy(corpo))
        assert (primeira.status_code, repetida.status_code) == (201, 200)
        assert repetida.json()["ja_existia"] is True
        assert repetida.json()["documento"] == primeira.json()["documento"]
        tenant_id = _tenant_id(tenant_pronto)
        assert await _contar(sessao_db, FiscalDocument, tenant_id=tenant_id) == 1
        assert (
            await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2", modelo=65)
            == 2
        )

    async def test_mesma_referencia_com_outro_corpo_e_conflito(
        self, cliente, tenant_pronto
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        corpo = venda(presencial=False)
        await _registrar(cliente, cab, corpo)
        outro = await _registrar(cliente, cab, {**corpo, "valor_total_cents": 1})
        assert outro.status_code == 409
        assert outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"

    async def test_cabecalho_diferente_da_referencia_e_recusado(
        self, cliente, tenant_pronto
    ) -> None:
        corpo = venda()
        resposta = await cliente.post(
            "/v2/vendas",
            json=corpo,
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": referencia()},
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"

    async def test_vendas_simultaneas_iguais_geram_um_documento_e_um_numero(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _regras(cliente, cab, REGRA_BALCAO)
        corpo = venda()
        respostas = await asyncio.gather(*(_registrar(cliente, cab, corpo) for _ in range(4)))
        codigos = sorted(r.status_code for r in respostas)
        assert codigos == [200, 200, 200, 201], [r.text for r in respostas]
        chaves = {r.json()["documento"]["chave"] for r in respostas}
        assert len(chaves) == 1
        tenant_id = _tenant_id(tenant_pronto)
        assert await _contar(sessao_db, Venda, tenant_id=tenant_id) == 1
        assert await _contar(sessao_db, DocumentoV2, tenant_id=tenant_id) == 1
        assert await _contar(sessao_db, FiscalDocument, tenant_id=tenant_id) == 1
        assert (
            await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2", modelo=65)
            == 2
        )

    async def test_pagamentos_simultaneos_emitem_uma_vez(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _regras(cliente, cab, REGRA_NFE_PAGAMENTO)
        corpo = venda(presencial=False)
        await _registrar(cliente, cab, corpo)
        respostas = await asyncio.gather(
            *(_pagar(cliente, cab, corpo["referencia"]) for _ in range(4))
        )
        assert all(r.status_code == 200 for r in respostas), [r.text for r in respostas]
        assert sorted(r.json()["ja_existia"] for r in respostas) == [False, True, True, True]
        tenant_id = _tenant_id(tenant_pronto)
        assert await _contar(sessao_db, FiscalDocument, tenant_id=tenant_id) == 1
        assert (
            await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2", modelo=55)
            == 2
        )


# ------------------------------------------------------------------------------- falhas e validação


class TestFalhas:
    @pytest.mark.parametrize("modelo", ["nfse", "nfce"])
    async def test_auditoria_que_falha_depois_da_autorizacao_nao_perde_a_nota(
        self, cliente, sessao_db, tenant_pronto, monkeypatch, modelo: str
    ) -> None:
        """A emissão confirma a nota no banco antes de a venda ser auditada: a falha ali não desfaz a nota, e repetir o
        pedido devolve a mesma, sem outro envio nem outro número."""
        from app.api.v2 import vendas as rota

        if modelo == "nfse":
            dados = await tenant_com_escopo(cliente)
            cab = dados["cabecalho"]
            await preparar_emissao_nfse(cliente, cab)
            await _regras(cliente, cab, REGRA_NFSE)
            corpo = venda(natureza="servico", mercadoria=False, nfce=False, servico=True)
            assert (await _registrar(cliente, cab, corpo)).status_code == 201

            async def disparar():
                return await _pagar(cliente, cab, corpo["referencia"])
        else:
            cab = tenant_pronto["cabecalho"]
            await _regras(cliente, cab, REGRA_BALCAO)
            corpo = venda()

            async def disparar():
                return await _registrar(cliente, cab, corpo)

        registrar = rota.auditoria.registrar

        async def falha(sessao, *, acao: str, **campos):
            if acao == "v2.venda.documento":
                raise RuntimeError("trilha indisponível")
            return await registrar(sessao, acao=acao, **campos)

        monkeypatch.setattr(rota.auditoria, "registrar", falha)
        with pytest.raises(RuntimeError, match="trilha indisponível"):
            await disparar()
        monkeypatch.setattr(rota.auditoria, "registrar", registrar)
        (nota,) = (await sessao_db.execute(select(FiscalDocument.id, FiscalDocument.chave))).all()
        assert nota.chave

        repetida = await disparar()

        assert repetida.status_code == 200, repetida.text
        assert repetida.json()["estado"] == "documento_solicitado"
        assert repetida.json()["documento"]["chave"] == nota.chave
        assert await _contar(sessao_db, FiscalDocument) == 1

    async def test_falha_antes_do_documento_desfaz_a_venda(self, cliente, sessao_db) -> None:
        """Sem A1 a emissão recusa antes de gravar: a venda não fica registrada pela metade."""
        dados = await tenant_com_escopo(cliente)
        cab = dados["cabecalho"]
        await _regras(cliente, cab, REGRA_BALCAO)
        corpo = venda()
        resposta = await _registrar(cliente, cab, corpo)
        assert resposta.status_code == 422 and resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"
        consulta = await cliente.get(f"/v2/vendas/{corpo['referencia']}", headers=cab)
        assert consulta.status_code == 404 and consulta.json()["codigo"] == "VENDA_NAO_ENCONTRADA"
        assert await _contar(sessao_db, Venda) == 0

    @pytest.mark.parametrize("certificado", [False, True], ids=["sem_config", "sem_certificado"])
    async def test_nfse_recusada_localmente_no_pagamento_deixa_a_venda_reprocessavel(
        self, cliente, sessao_db, certificado
    ) -> None:
        """A recusa local da NFS-e (sem configuração fiscal ou sem A1) não grava `documento_solicitado`.

        A emissão v1 confirma a fatura e o evento de erro nas recusas locais; dentro da venda isso levava junto
        o estado `documento_solicitado` sem documento, e o reenvio caía no curto-circuito e nunca emitia.
        """
        dados = await tenant_com_escopo(cliente)
        cab = dados["cabecalho"]
        if certificado:
            # Configuração fiscal presente, A1 ausente: a recusa vem depois da rota e do cIndOp.
            await preparar_emissao_nfse(cliente, cab)
            for a1 in (await cliente.get("/v1/me/certificados", headers=cab)).json():
                removido = await cliente.delete(f"/v1/me/certificados/{a1['id']}", headers=cab)
                assert removido.status_code == 204
        await _regras(cliente, cab, REGRA_NFSE)
        corpo = venda(natureza="servico", mercadoria=False, nfce=False, servico=True)
        ref = corpo["referencia"]
        await _registrar(cliente, cab, corpo)

        recusada = await _pagar(cliente, cab, ref)
        assert recusada.status_code == 422, recusada.text
        estado = (await cliente.get(f"/v2/vendas/{ref}", headers=cab)).json()
        assert estado["estado"] == "aguardando_gatilho" and estado["documento"] is None
        assert estado["pagamento_confirmado_em"] is None
        tenant_id = uuid.UUID(dados["tenant"]["id"])
        assert await _contar(sessao_db, Invoice, tenant_id=tenant_id) == 0

        await preparar_emissao_nfse(cliente, cab)
        emitida = await _pagar(cliente, cab, ref)
        assert emitida.status_code == 200, emitida.text
        assert emitida.json()["estado"] == "documento_solicitado"
        assert emitida.json()["documento"]["estado"] == StatusFatura.AUTORIZADA.value

    async def test_nfse_recusada_localmente_no_registro_nao_grava_a_venda(
        self, cliente, sessao_db
    ) -> None:
        dados = await tenant_com_escopo(cliente)
        cab = dados["cabecalho"]
        await _regras(cliente, cab, {**REGRA_NFSE, "gatilho": "venda_registrada"})
        corpo = venda(natureza="servico", mercadoria=False, nfce=False, servico=True)

        recusada = await _registrar(cliente, cab, corpo)
        assert recusada.status_code == 422, recusada.text
        consulta = await cliente.get(f"/v2/vendas/{corpo['referencia']}", headers=cab)
        assert consulta.status_code == 404
        assert await _contar(sessao_db, Invoice, tenant_id=uuid.UUID(dados["tenant"]["id"])) == 0

        await preparar_emissao_nfse(cliente, cab)
        emitida = await _registrar(cliente, cab, corpo)
        assert emitida.status_code == 201, emitida.text
        assert emitida.json()["documento"]["estado"] == StatusFatura.AUTORIZADA.value

    async def test_nfe_recusada_localmente_no_pagamento_deixa_a_venda_reprocessavel(
        self, cliente, sessao_db, transporte_falso
    ) -> None:
        """NF-e: a recusa local (sem A1) vem antes do documento v2 e não confirma nada; o reenvio emite."""
        dados = await tenant_com_escopo(cliente)
        cab = dados["cabecalho"]
        await _regras(cliente, cab, REGRA_NFE_PAGAMENTO)
        corpo = venda(presencial=False)
        await _registrar(cliente, cab, corpo)

        recusada = await _pagar(cliente, cab, corpo["referencia"])
        assert recusada.status_code == 422 and recusada.json()["codigo"] == "CERTIFICADO_AUSENTE"
        estado = (await cliente.get(f"/v2/vendas/{corpo['referencia']}", headers=cab)).json()
        assert estado["estado"] == "aguardando_gatilho" and estado["documento"] is None
        assert await _contar(sessao_db, DocumentoV2) == 0

        await cliente.post(
            "/v1/me/certificados",
            files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
            data={"senha": SENHA.decode(), "apelido": "a1"},
            headers=cab,
        )
        emitida = await _pagar(cliente, cab, corpo["referencia"])
        assert emitida.status_code == 200, emitida.text
        assert emitida.json()["documento"]["modelo"] == "nfe"

    async def test_regra_que_pede_corpo_ausente_e_recusada_e_a_venda_continua_esperando(
        self, cliente, tenant_pronto
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _regras(cliente, cab, {**REGRA_NFE_PAGAMENTO, "acao": "emitir_nfse"})
        corpo = venda(presencial=False)
        await _registrar(cliente, cab, corpo)
        resposta = await _pagar(cliente, cab, corpo["referencia"])
        assert resposta.status_code == 422 and "servico" in resposta.json()["detail"]
        estado = (await cliente.get(f"/v2/vendas/{corpo['referencia']}", headers=cab)).json()
        assert (
            estado["estado"] == "aguardando_gatilho" and estado["pagamento_confirmado_em"] is None
        )

    async def test_nfce_sem_dados_da_nfce_e_recusada_pela_emissao(
        self, cliente, tenant_pronto
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _regras(cliente, cab, REGRA_BALCAO)
        resposta = await _registrar(cliente, cab, venda(nfce=False))
        assert resposta.status_code == 422
        assert any(d.get("campo") == "nfce" for d in resposta.json()["detalhes"])

    @pytest.mark.parametrize(
        ("ajuste", "campo"),
        [
            (lambda c: (c.pop("mercadoria"), c.pop("nfce")), "mercadoria"),
            (lambda c: c["mercadoria"].update(referencia="x" * 32), "mercadoria.referencia"),
            (lambda c: c["mercadoria"].update(nfce=dict(NFCE)), "mercadoria.nfce"),
            (lambda c: c["mercadoria"].pop("emitente"), "mercadoria.emitente"),
            (
                lambda c: c.update(servico={**CORPO_NFSE, "idempotency_key": "chave-12345"}),
                "servico.idempotency_key",
            ),
            (lambda c: c.update(servico={"descricao": "sem valor"}), "servico.valor"),
        ],
    )
    async def test_corpo_invalido_e_recusado_ao_registrar(
        self, cliente, tenant_pronto, ajuste, campo
    ) -> None:
        corpo = venda()
        ajuste(corpo)
        resposta = await _registrar(cliente, tenant_pronto["cabecalho"], corpo)
        assert resposta.status_code == 422, resposta.text
        assert campo in {d["campo"] for d in resposta.json()["detalhes"]}

    @pytest.mark.parametrize(
        ("ajuste", "campo"),
        [
            (lambda c: c.update(servico=dict(CORPO_NFSE)), "servico"),
            (lambda c: c.update(natureza="servico", servico=dict(CORPO_NFSE)), "mercadoria"),
            (
                lambda c: (
                    c.pop("mercadoria"),
                    c.update(natureza="servico", servico=dict(CORPO_NFSE)),
                ),
                "nfce",
            ),
        ],
    )
    async def test_natureza_e_corpo_incoerentes_sao_recusados_sem_gravar(
        self, cliente, tenant_pronto, sessao_db, ajuste, campo
    ) -> None:
        corpo = venda()
        ajuste(corpo)
        resposta = await _registrar(cliente, tenant_pronto["cabecalho"], corpo)
        assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert campo in {d["campo"] for d in resposta.json()["detalhes"]}
        assert await _contar(sessao_db, Venda) == 0

    async def test_regra_de_mercadoria_para_venda_de_servico_e_recusada(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _regras(cliente, cab, {**REGRA_NFSE, "condicoes": [], "acao": "emitir_nfe"})
        corpo = venda(natureza="servico", mercadoria=False, nfce=False, servico=True)
        await _registrar(cliente, cab, corpo)
        resposta = await _pagar(cliente, cab, corpo["referencia"])
        assert resposta.status_code == 422 and "venda de servico" in resposta.json()["detail"]
        assert await _contar(sessao_db, DocumentoV2) == 0

    async def test_pagamento_de_venda_inexistente_e_404(self, cliente, tenant_pronto) -> None:
        resposta = await _pagar(cliente, tenant_pronto["cabecalho"], referencia())
        assert resposta.status_code == 404 and resposta.json()["codigo"] == "VENDA_NAO_ENCONTRADA"

    def test_venda_recusa_uf_de_destino_fora_do_padrao(self) -> None:
        with pytest.raises(ValidationError):
            vendas.VendaIn.model_validate({**venda(), "uf_destino": "go"})


# ------------------------------------------------------------------------------- multiconsumidor


class TestTrilha:
    async def test_toda_escrita_da_venda_vai_para_a_auditoria_sem_o_corpo(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _regras(cliente, cab, REGRA_NFE_PAGAMENTO)
        corpo = venda(presencial=False)
        await _registrar(cliente, cab, corpo)
        await _pagar(cliente, cab, corpo["referencia"])
        sessao_db.expire_all()
        eventos = (
            await sessao_db.execute(
                select(AuditoriaEvento.acao, AuditoriaEvento.resultado, AuditoriaEvento.detalhe)
                .where(
                    AuditoriaEvento.recurso_id
                    == resumo_do_chamador(
                        uuid.UUID(tenant_pronto["tenant"]["id"]), corpo["referencia"]
                    )
                )
                .order_by(AuditoriaEvento.criado_em)
            )
        ).all()
        assert [(acao, resultado) for acao, resultado, _ in eventos] == [
            ("v2.venda.registrar", "aguardando_gatilho"),
            ("v2.venda.documento", "nfe:pagamento_confirmado:r1"),
            ("v2.venda.pagamento", "documento_solicitado"),
        ]
        assert all(corpo["mercadoria"]["destinatario"]["documento"] not in repr(e) for e in eventos)


class TestIsolamento:
    async def test_venda_de_outro_tenant_e_igual_a_inexistente(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _regras(cliente, cab, REGRA_NFE_PAGAMENTO)
        corpo = venda(presencial=False)
        await _registrar(cliente, cab, corpo)
        outro = (await tenant_com_escopo(cliente))["cabecalho"]
        lida = await cliente.get(f"/v2/vendas/{corpo['referencia']}", headers=outro)
        paga = await _pagar(cliente, outro, corpo["referencia"])
        inexistente = await cliente.get(f"/v2/vendas/{referencia()}", headers=outro)
        for resposta in (lida, paga):
            assert resposta.status_code == 404
            assert (
                resposta.json()["codigo"] == inexistente.json()["codigo"] == "VENDA_NAO_ENCONTRADA"
            )
        assert await _contar(sessao_db, DocumentoV2) == 0, "o gatilho de outro tenant não emite"
        # A mesma referência no outro tenant é outra venda: o escopo da idempotência é o tenant.
        assert (await _registrar(cliente, outro, corpo)).status_code == 201


class TestVinculado:
    async def test_vinculado_vende_mas_nao_muda_as_regras_do_tenant(
        self, cliente, app_teste
    ) -> None:
        ligar_admin(app_teste)
        dono = await criar_consumidor(cliente)
        outro = await criar_consumidor(cliente)
        tenant = await criar_tenant(cliente, dono, escopos=["leitura", "emissao"])
        vinculo = await vincular(cliente, tenant, outro, ["leitura", "emissao"])
        bloqueado = await cliente.put(
            "/v1/me/regras-documento", json={"regras": [REGRA_BALCAO]}, headers=vinculo["cab"]
        )
        assert bloqueado.status_code == 403
        assert (
            await cliente.get("/v1/me/regras-documento", headers=vinculo["cab"])
        ).status_code == 403
        corpo = venda(presencial=False)
        registrada = await _registrar(cliente, vinculo["cab"], corpo)
        assert registrada.status_code == 201, registrada.text
        lida = await cliente.get(f"/v2/vendas/{corpo['referencia']}", headers=tenant["cab"])
        assert lida.json()["estado"] == "aguardando_gatilho"


async def _gravar_como_antes(cliente, cab: dict, corpo: dict, monkeypatch) -> None:
    """Registra a venda como quando `_cents` aceitava texto: o corpo cru e a impressão dele ficam no banco."""
    from app.api.v2 import vendas as rota
    from app.contrato_v2.tipos import lendo_texto

    original = rota._validar_corpos

    def lendo(registrada) -> None:
        with lendo_texto():
            original(registrada)

    with monkeypatch.context() as antes:
        antes.setattr(rota, "_validar_corpos", lendo)
        antes.setattr(rota, "exigir_inteiros", lambda _venda: None)
        gravada = await _registrar(cliente, cab, corpo)
    assert gravada.status_code == 201, gravada.text


def _em_texto(corpo: dict, forma=str) -> dict:
    novo = copy.deepcopy(corpo)
    novo["valor_total_cents"] = forma(novo["valor_total_cents"])
    item = novo["mercadoria"]["itens"][0]
    item["vProd_cents"] = forma(item["vProd_cents"])
    return novo


@pytest.mark.parametrize("valor", ["25000", "250.00", 25000.0, True])
async def test_valor_da_venda_nova_que_nao_e_inteiro_e_422_e_nao_escolhe_outro_documento(
    cliente, tenant_pronto, sessao_db, valor
) -> None:
    """R$ 250,00 em reais virava R$ 2,50, e a regra por valor escolhia a NFC-e em vez da NF-e."""
    cab = tenant_pronto["cabecalho"]
    alta = {
        "nome": "de R$ 200,00 para cima sai NF-e",
        "gatilho": "venda_registrada",
        "condicoes": [_condicao("valor_total_cents", 20000, "maior_ou_igual")],
        "acao": "emitir_nfe",
    }
    await _regras(cliente, cab, alta, REGRA_BALCAO)
    corpo = venda(valor=25000)

    recusada = await _registrar(cliente, cab, {**corpo, "valor_total_cents": valor})

    assert recusada.status_code == 422, recusada.text
    assert [e["loc"] for e in recusada.json()["detail"]] == [["body", "valor_total_cents"]]
    assert await _contar(sessao_db, Venda) == await _contar(sessao_db, DocumentoV2) == 0
    certa = await _registrar(cliente, cab, corpo)
    assert certa.status_code == 201 and certa.json()["documento"]["modelo"] == "nfe", certa.text


async def test_centavos_em_texto_no_corpo_da_venda_nova_e_422(cliente, tenant_pronto) -> None:
    corpo = venda()
    corpo["mercadoria"]["itens"][0]["vProd_cents"] = "10000"
    recusada = await _registrar(cliente, tenant_pronto["cabecalho"], corpo)
    assert recusada.status_code == 422, recusada.text
    assert [d["campo"] for d in recusada.json()["detalhes"]] == ["mercadoria.itens.0.vProd_cents"]


@pytest.mark.parametrize("gravada_em_texto", [True, False], ids=["texto", "inteiro"])
async def test_a_mesma_venda_em_texto_ou_inteiro_repete_a_gravada_e_emite_uma_vez(
    cliente, tenant_pronto, sessao_db, monkeypatch, gravada_em_texto
) -> None:
    cab = tenant_pronto["cabecalho"]
    await _regras(cliente, cab, REGRA_NFE_PAGAMENTO)
    inteiro = venda()
    texto = _em_texto(inteiro)
    await _gravar_como_antes(cliente, cab, texto if gravada_em_texto else inteiro, monkeypatch)

    for repetida in (texto, inteiro, _em_texto(inteiro, lambda v: f"{v}.00")):
        resposta = await _registrar(cliente, cab, repetida)
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["ja_existia"] is True
    # Outro valor, em qualquer forma, é outro corpo.
    for outra in (_em_texto(inteiro, lambda v: str(v + 1)), {**inteiro, "valor_total_cents": 1}):
        conflito = await _registrar(cliente, cab, outra)
        assert conflito.status_code == 409, conflito.text
        assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    paga = await _pagar(cliente, cab, inteiro["referencia"])
    assert paga.status_code == 200 and paga.json()["documento"]["estado"] == "autorizado", paga.text
    assert await _contar(sessao_db, DocumentoV2) == 1


def test_comparacao_da_venda_so_converte_os_campos_de_valor() -> None:
    from app.contrato_v2.repeticao import com_inteiros

    cru = {"a_cents": "7.00", "p_ppm": True, "n": "7", "l": [{"b_cents": 7.0}, "8"], "x_cents": "z"}
    assert com_inteiros(cru) == {
        "a_cents": 7,
        "p_ppm": 1,
        "n": "7",
        "l": [{"b_cents": 7}, "8"],
        "x_cents": "z",
    }


@pytest.mark.parametrize("estrago", ["competencia_invalida", "servico_nulo"])
async def test_venda_de_servico_antiga_fora_do_contrato_recusa_sem_500_e_guarda_o_pagamento(
    cliente, sessao_db, estrago
) -> None:
    """Venda de serviço gravada antes das regras da competência (13/12 e 19/12), com `competencia` inválida ou sem o
    `servico`: a confirmação do pagamento responde erro do catálogo (422), nunca 500, e o pagamento informado fica."""
    from app.db.models.vendas import Venda
    from sqlalchemy import update

    dados = await tenant_com_escopo(cliente)
    cab = dados["cabecalho"]
    await _regras(cliente, cab, REGRA_NFSE)
    corpo = venda(natureza="servico", mercadoria=False, nfce=False, servico=True)
    ref = corpo["referencia"]
    assert (await _registrar(cliente, cab, corpo)).status_code in (200, 201)
    gravado = dict(corpo)
    gravado["servico"] = (
        None if estrago == "servico_nulo" else {**corpo["servico"], "competencia": "2026-13"}
    )
    await sessao_db.execute(update(Venda).where(Venda.referencia == ref).values(corpo=gravado))
    await sessao_db.commit()

    recusada = await _pagar(cliente, cab, ref)
    assert recusada.status_code == 422, recusada.text
    assert recusada.json()["codigo"] == "PEDIDO_INVALIDO"
    estado = (await cliente.get(f"/v2/vendas/{ref}", headers=cab)).json()
    assert estado["pagamento_confirmado_em"] is not None
    assert estado["estado"] == "aguardando_gatilho" and estado["documento"] is None


async def test_venda_gravada_sem_campo_hoje_obrigatorio_diz_o_campo_e_guarda_o_pagamento(
    cliente, sessao_db
) -> None:
    """O próprio corpo da venda, e não o da nota, está fora do contrato de hoje: 422 com o campo, nunca 500."""
    from sqlalchemy import update

    dados = await tenant_com_escopo(cliente)
    cab = dados["cabecalho"]
    await _regras(cliente, cab, REGRA_NFSE)
    corpo = venda(natureza="servico", mercadoria=False, nfce=False, servico=True)
    ref = corpo["referencia"]
    assert (await _registrar(cliente, cab, corpo)).status_code in (200, 201)
    gravado = {campo: valor for campo, valor in corpo.items() if campo != "presencial"}
    await sessao_db.execute(update(Venda).where(Venda.referencia == ref).values(corpo=gravado))
    await sessao_db.commit()

    recusada = await _pagar(cliente, cab, ref)

    assert recusada.status_code == 422, recusada.text
    assert recusada.json()["codigo"] == "PEDIDO_INVALIDO"
    assert [d["campo"] for d in recusada.json()["detalhes"]] == ["venda.presencial"]
    estado = (await cliente.get(f"/v2/vendas/{ref}", headers=cab)).json()
    assert estado["pagamento_confirmado_em"] is not None
    assert estado["estado"] == "aguardando_gatilho" and estado["documento"] is None
