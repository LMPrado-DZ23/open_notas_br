"""Caixa Postal e DTE pelo Integra Contador, contra o simulador e PostgreSQL real.

O que se prova: a lista pagina de 50 em 50 pelo ponteiro e filtra como a página; o detalhe registra a ciência
(trilha gravada antes e depois, sem o conteúdo da mensagem) e destrava os anexos, que sem ciência são recusados; a
URL pré-assinada volta ao chamador e não fica gravada em lugar nenhum; o indicador de novas (Monitorar) e a
quantidade seguem o estado das mensagens; o DTE é só de pessoa jurídica; entrada fora da página não sai; o
outro tenant não enxerga mensagem, ciência nem trilha.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.integra_contador import OperacaoIntegraContador
from app.integra_contador import catalogo, contratos
from app.integra_contador import servico as integra
from app.integra_contador.simulador import SimuladorIntegraContador
from app.integra_contador.simulador_base import Recusa
from sqlalchemy import func, select

from tests.test_integra_contador_cliente import CHAVE, CONTRATANTE, SEGREDO
from tests.test_integra_contador_rotas import CONTRIBUINTE, _simulador, _tenant, configuracao
from tests.test_integra_contador_servicos import _consultar, _pronto

__all__ = ["configuracao"]

CPF = "52998224725"
URL_ANEXO = {"servico": "URLANEXOMSG66", "chave": "00088/oficio.pdf", "idVersao": "V1"}


def _mensagem(
    isn: int, *, lida: bool = False, favorita: bool = False, **extra: Any
) -> dict[str, Any]:
    return {
        "codigoSistemaRemetente": "00019",
        "codigoModelo": "00007",
        "dataEnvio": "20261201",
        "horaEnvio": "092949",
        "numeroControle": f"2026/{isn:015d}",
        "indicadorLeitura": "1" if lida else "0",
        "indicadorFavorito": "1" if favorita else "0",
        "dataLeitura": "",
        "horaLeitura": "",
        "dataExclusao": "",
        "horaExclusao": "",
        "dataCiencia": "",
        "assuntoModelo": "Aviso ++VARIAVEL++",
        "dataValidade": "20271201",
        "origemModelo": "1",
        "valorParametroAssunto": "123",
        "relevancia": "2" if favorita else "1",
        "isn": f"{isn:010d}",
        "tipoOrigem": "1",
        "descricaoOrigem": "RECEITA FEDERAL DO BRASIL",
        "corpoModelo": "<p>texto da mensagem</p>",
        "variaveis": ["a"],
        **extra,
    }


def _lista(**extra: Any) -> dict[str, Any]:
    return {"servico": "MSGCONTRIBUINTE61", "statusLeitura": 0, "indicadorPagina": 0, **extra}


async def test_lista_pagina_de_cinquenta_pelo_ponteiro(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    _simulador(tenant).servicos.caixa_postal.mensagens[CONTRIBUINTE] = [
        _mensagem(isn) for isn in range(1, 53)
    ]
    primeira = await _consultar(cliente, tenant, _lista())
    assert primeira.status_code == 200, primeira.text
    dados = primeira.json()["dados"]
    assert dados["quantidadeMensagens"] == 50
    assert dados["indicadorUltimaPagina"] == "N"
    assert dados["listaMensagens"][0]["isn"] == "0000000001"
    assert "corpoModelo" not in dados["listaMensagens"][0]
    segunda = await _consultar(
        cliente,
        tenant,
        _lista(indicadorPagina=1, ponteiroPagina=dados["ponteiroProximaPagina"]),
    )
    assert segunda.json()["dados"]["quantidadeMensagens"] == 2
    assert segunda.json()["dados"]["indicadorUltimaPagina"] == "S"
    # Depois da última página não há o que listar: `Erro-CAIXAPOSTAL-02` (404 no simulador).
    alem = await _consultar(cliente, tenant, _lista(indicadorPagina=1, ponteiroPagina="9" * 24))
    assert alem.status_code == 422
    assert alem.json()["mensagens"][0]["codigo"] == "Erro-CAIXAPOSTAL-02"


async def test_lista_filtra_por_leitura_favorita_e_cnpj(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    _simulador(tenant).servicos.caixa_postal.mensagens[CONTRIBUINTE] = [
        _mensagem(1, lida=True),
        _mensagem(2),
        _mensagem(3, favorita=True),
    ]

    async def isns(**filtro: Any) -> list[str]:
        resposta = await _consultar(cliente, tenant, _lista(**filtro))
        assert resposta.status_code == 200, resposta.text
        return [m["isn"] for m in resposta.json()["dados"]["listaMensagens"]]

    assert await isns() == ["0000000001", "0000000002", "0000000003"]
    assert await isns(statusLeitura=1) == ["0000000001"]
    assert await isns(statusLeitura=2) == ["0000000002", "0000000003"]
    assert await isns(indicadorFavorito=1) == ["0000000003"]
    assert await isns(cnpjReferencia=CONTRIBUINTE) == ["0000000001", "0000000002", "0000000003"]
    outra_base = await _consultar(cliente, tenant, _lista(cnpjReferencia="00000000000191"))
    assert outra_base.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-CAIXAPOSTAL-10"
    sem_nenhuma = await _consultar(cliente, tenant, _lista(statusLeitura=1, indicadorFavorito=1))
    assert sem_nenhuma.json()["mensagens"][0]["codigo"] == "Erro-CAIXAPOSTAL-02"


async def test_detalhe_registra_ciencia_com_trilha_e_destrava_os_anexos(
    cliente, configuracao, sessao_db
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    estado = simulador.servicos.caixa_postal
    estado.mensagens[CONTRIBUINTE] = [_mensagem(7)]
    estado.anexos["0000000007"] = {
        "anexosMensagem": [{"chave": "00088/oficio.pdf", "idVersao": "V1"}],
        "anexosModelo": [{"chave": "00088/manual.pdf", "idVersao": "V2"}],
    }
    sem_ciencia = await _consultar(cliente, tenant, {"servico": "ANEXOSMSG65", "isn": "0000000007"})
    assert sem_ciencia.status_code == 422
    assert sem_ciencia.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-CAIXAPOSTAL-0E"
    url_sem_ciencia = await _consultar(cliente, tenant, URL_ANEXO)
    assert url_sem_ciencia.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-CAIXAPOSTAL-0E"
    assert "obtenção de URL" in url_sem_ciencia.json()["mensagens"][0]["texto"]

    detalhe = await _consultar(
        cliente,
        tenant,
        {"servico": "MSGDETALHAMENTO62", "isn": "0000000007", "confirmar_ciencia": True},
    )
    assert detalhe.status_code == 200, detalhe.text
    mensagem = detalhe.json()["dados"]["conteudo"][0]
    assert mensagem["corpoModelo"] == "<p>texto da mensagem</p>"
    assert mensagem["dataCiencia"] == "20270101"
    assert (CONTRIBUINTE, "0000000007") in estado.ciencias

    eventos = list(
        await sessao_db.scalars(
            select(AuditoriaEvento)
            .where(AuditoriaEvento.acao == "integra_contador.caixapostal.ciencia")
            .order_by(AuditoriaEvento.criado_em)
        )
    )
    assert [e.resultado for e in eventos] == ["solicitada", "registrada"]
    assert {e.recurso_id for e in eventos} == {"0000000007"}
    assert "texto da mensagem" not in str([e.detalhe for e in eventos])

    anexos = await _consultar(cliente, tenant, {"servico": "ANEXOSMSG65", "isn": "0000000007"})
    assert anexos.json()["dados"]["conteudo"][0]["anexosModelo"] == [
        {"chave": "00088/manual.pdf", "idVersao": "V2"}
    ]
    url = await _consultar(cliente, tenant, URL_ANEXO)
    assert url.json()["dados"]["conteudo"][0]["urlPreAssinada"].startswith(
        "https://anexos-simulados.invalid/00088/oficio.pdf"
    )
    # A URL dá acesso sem autenticação por 5 minutos: nada do motor a grava (operação, trilha ou prova).
    assert await sessao_db.scalar(select(func.count()).select_from(OperacaoIntegraContador)) == 0
    todas = await sessao_db.scalars(select(AuditoriaEvento))
    assert "anexos-simulados" not in str([(e.detalhe, e.recurso_id, e.resultado) for e in todas])


async def test_ciencia_da_mensagem_de_outro_contribuinte_e_inexistente_ou_expirada(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    estado = _simulador(tenant).servicos.caixa_postal
    estado.mensagens["22333444000181"] = [_mensagem(9)]
    estado.mensagens[CONTRIBUINTE] = [_mensagem(10, dataValidade="20261201")]
    alheia = await _consultar(
        cliente,
        tenant,
        {"servico": "MSGDETALHAMENTO62", "isn": "0000000009", "confirmar_ciencia": True},
    )
    assert alheia.json()["codigo"] == CodigoErro.INTEGRA_CONTADOR_ACESSO_NEGADO.value
    assert alheia.json()["mensagens"][0]["codigo"] == "AcessoNegado-CAIXAPOSTAL-13"
    inexistente = await _consultar(
        cliente,
        tenant,
        {"servico": "MSGDETALHAMENTO62", "isn": "0000000099", "confirmar_ciencia": True},
    )
    assert inexistente.json()["mensagens"][0]["codigo"] == "Erro-CAIXAPOSTAL-02"
    expirada = await _consultar(
        cliente,
        tenant,
        {"servico": "MSGDETALHAMENTO62", "isn": "0000000010", "confirmar_ciencia": True},
    )
    assert expirada.json()["mensagens"][0]["codigo"] == "Erro-CAIXAPOSTAL-03"
    assert estado.ciencias == set()


async def test_ciencia_sem_confirmacao_explicita_nao_sai_nem_gasta(
    cliente, configuracao, sessao_db
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.servicos.caixa_postal.mensagens[CONTRIBUINTE] = [_mensagem(7)]
    for corpo in (
        {"servico": "MSGDETALHAMENTO62", "isn": "0000000007"},
        {"servico": "MSGDETALHAMENTO62", "isn": "0000000007", "confirmar_ciencia": False},
    ):
        recusada = await _consultar(cliente, tenant, corpo)
        assert recusada.status_code == 422
        assert recusada.json()["codigo"] == "INTEGRA_CONTADOR_CIENCIA_NAO_CONFIRMADA"
        assert "registra a ciência da intimação" in recusada.json()["detail"]
    assert simulador.chamadas == []
    assert simulador.autenticacoes == 0
    assert simulador.servicos.caixa_postal.ciencias == set()
    assert (
        await sessao_db.scalar(
            select(func.count())
            .select_from(AuditoriaEvento)
            .where(AuditoriaEvento.acao == "integra_contador.caixapostal.ciencia")
        )
        == 0
    )
    # Antes até da credencial: o motor recusa primeiro.
    sem_credencial = await _tenant(cliente)
    antes = await _consultar(
        cliente, sem_credencial, {"servico": "MSGDETALHAMENTO62", "isn": "0000000007"}
    )
    assert antes.json()["codigo"] == "INTEGRA_CONTADOR_CIENCIA_NAO_CONFIRMADA"
    # O campo é do motor: a Receita recebe só o `isn`.
    assert contratos.DetalharMensagem(
        servico="MSGDETALHAMENTO62", isn="0000000007", confirmar_ciencia=True
    ).dados() == {"isn": "0000000007"}
    ok = await _consultar(
        cliente,
        tenant,
        {"servico": "MSGDETALHAMENTO62", "isn": "0000000007", "confirmar_ciencia": True},
    )
    assert ok.status_code == 200
    eventos = list(
        await sessao_db.scalars(
            select(AuditoriaEvento).where(
                AuditoriaEvento.acao == "integra_contador.caixapostal.ciencia"
            )
        )
    )
    assert len(eventos) == 2
    assert all("confirmar_ciencia=true por" in e.detalhe["motivo"] for e in eventos)


async def _resultados_da_ciencia(sessao_db) -> list[str | None]:
    eventos = await sessao_db.scalars(
        select(AuditoriaEvento)
        .where(AuditoriaEvento.acao == "integra_contador.caixapostal.ciencia")
        .order_by(AuditoriaEvento.criado_em)
    )
    return [e.resultado for e in eventos]


@pytest.mark.parametrize(
    ("preparar", "esperado", "status"),
    [
        ("sem_prova", ["solicitada", "sem_prova_de_ciencia"], 200),
        ("queda", ["solicitada", "indeterminada"], 503),
        ("recusa", ["solicitada", "recusada"], 422),
    ],
)
async def test_trilha_so_afirma_ciencia_com_a_prova_da_pagina(
    cliente, configuracao, sessao_db, preparar: str, esperado: list[str], status: int
) -> None:
    """A prova é `Sucesso-CAIXAPOSTAL-00` com `dados.codigo` "00" (página de mensagens e tabela de saída do 62)."""
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.servicos.caixa_postal.mensagens[CONTRIBUINTE] = [_mensagem(7)]
    isn = "0000000007"
    if preparar == "sem_prova":
        simulador.servicos.caixa_postal.detalhe_sem_prova = True
    elif preparar == "queda":
        for _ in range(3):
            simulador.falhar("MSGDETALHAMENTO62", None)
    else:
        isn = "0000000099"  # não existe: Erro-CAIXAPOSTAL-02
    resposta = await _consultar(
        cliente,
        tenant,
        {"servico": "MSGDETALHAMENTO62", "isn": isn, "confirmar_ciencia": True},
    )
    assert resposta.status_code == status, resposta.text
    assert await _resultados_da_ciencia(sessao_db) == esperado


@pytest.mark.parametrize(
    ("falha", "esperado"),
    [
        # Barrado pelo próprio motor: nada saiu.
        (ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_LIMITE_EXCEDIDO), "nao_enviada"),
        (ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_INVALIDA), "nao_enviada"),
        # A Receita recusou.
        (ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_PROCURACAO_AUSENTE), "recusada"),
        # Sem prova de que nada ocorreu, a trilha não afirma recusa.
        (ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO), "indeterminada"),
        (RuntimeError("resposta ilegível"), "indeterminada"),
    ],
)
async def test_trilha_da_ciencia_so_afirma_recusa_com_recusa(
    cliente, configuracao, sessao_db, monkeypatch, falha: Exception, esperado: str
) -> None:
    async def falhar(*_a, **_k):
        raise falha

    tenant = await _pronto(cliente)
    monkeypatch.setattr(integra, "ler", falhar)
    pedido = {"servico": "MSGDETALHAMENTO62", "isn": "0000000007", "confirmar_ciencia": True}
    if isinstance(falha, RuntimeError):
        with pytest.raises(RuntimeError):
            await _consultar(cliente, tenant, pedido)
    else:
        resposta = await _consultar(cliente, tenant, pedido)
        assert resposta.json()["codigo"] == falha.codigo.value
    assert await _resultados_da_ciencia(sessao_db) == ["solicitada", esperado]


async def test_trilha_sem_credencial_diz_que_nada_saiu(cliente, configuracao, sessao_db) -> None:
    pedido = {"servico": "MSGDETALHAMENTO62", "isn": "0000000007", "confirmar_ciencia": True}
    await _consultar(cliente, await _tenant(cliente), pedido)
    assert await _resultados_da_ciencia(sessao_db) == ["solicitada", "nao_enviada"]


async def test_servico_fora_do_catalogo_so_no_simulador(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    sem_credencial = await _tenant(cliente)
    for pedido in (
        {"servico": "QTQMSG64"},
        {"servico": "ANEXOSMSG65", "isn": "0000000001"},
        URL_ANEXO,
    ):
        for quem in (tenant, sem_credencial):
            recusada = await _consultar(cliente, quem, pedido, ambiente="producao")
            assert recusada.status_code == 422
            assert recusada.json()["codigo"] == "INTEGRA_CONTADOR_SERVICO_SEM_CATALOGO"
            assert "Catálogo de Serviços" in recusada.json()["detail"]
    assert simulador.chamadas == []
    assert simulador.autenticacoes == 0
    # No simulador continuam funcionando; os do catálogo oficial seguem o caminho normal em produção.
    assert (await _consultar(cliente, tenant, {"servico": "QTQMSG64"})).status_code == 200
    producao = await _consultar(cliente, tenant, {"servico": "INNOVAMSG63"}, ambiente="producao")
    assert producao.json()["codigo"] != "INTEGRA_CONTADOR_SERVICO_SEM_CATALOGO"


async def test_url_de_anexo_que_o_contribuinte_nao_tem(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    desconhecida = await _consultar(cliente, tenant, URL_ANEXO)
    assert desconhecida.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-CAIXAPOSTAL-0D"
    anexos = await _consultar(cliente, tenant, {"servico": "ANEXOSMSG65", "isn": "0000000001"})
    assert anexos.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-CAIXAPOSTAL-0D"


async def test_indicador_de_novas_e_quantidades_seguem_as_mensagens(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    estado = simulador.servicos.caixa_postal

    async def indicador() -> str:
        resposta = await _consultar(cliente, tenant, {"servico": "INNOVAMSG63"})
        assert resposta.status_code == 200, resposta.text
        return resposta.json()["dados"]["conteudo"][0]["indicadorMensagensNovas"]

    estado.mensagens[CONTRIBUINTE] = [_mensagem(1, lida=True)]
    assert await indicador() == "0"
    estado.mensagens[CONTRIBUINTE].append(_mensagem(2, favorita=True))
    assert await indicador() == "1"
    estado.mensagens[CONTRIBUINTE].append(_mensagem(3))
    assert await indicador() == "2"
    quantidades = await _consultar(cliente, tenant, {"servico": "QTQMSG64"})
    assert quantidades.json()["dados"]["conteudo"][0] == {
        "quantidadeMensagensLidas": "000000001",
        "quantidadeMensagensNaoLidas": "000000002",
        "quantidadeMensagensNovas": "000000002",
        "quantidadeMensagensFavoritas": "000000001",
        "quantidadeMensagensRelevantes": "000000001",
    }
    # O indicador é `/Monitorar`; o resto, `/Consultar`.
    assert ("Monitorar", "INNOVAMSG63") in simulador.chamadas
    assert ("Consultar", "QTQMSG64") in simulador.chamadas


async def test_dte_so_de_pessoa_juridica(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    padrao = await _consultar(cliente, tenant, {"servico": "CONSULTASITUACAODTE111"})
    assert padrao.json()["dados"] == {
        "indicadorEnquadramento": -1,
        "statusEnquadramento": "NI Não optante",
    }
    simulador.servicos.caixa_postal.dte[CONTRIBUINTE[:8]] = 2
    optante = await _consultar(cliente, tenant, {"servico": "CONSULTASITUACAODTE111"})
    assert optante.json()["dados"]["statusEnquadramento"] == "NI Optante DTE e Simples"
    assert optante.json()["mensagens"][0]["codigo"] == "Sucesso-DTE-01"
    por_cpf = await _consultar(
        cliente, tenant, {"servico": "CONSULTASITUACAODTE111"}, contribuinte=CPF
    )
    assert por_cpf.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-ICGERENCIADOR-043"
    # O Caixa Postal aceita pessoa física ("tipo 1 e 2").
    pessoa_fisica = await _consultar(cliente, tenant, {"servico": "QTQMSG64"}, contribuinte=CPF)
    assert pessoa_fisica.status_code == 200, pessoa_fisica.text


@pytest.mark.parametrize(
    "pedido",
    [
        _lista(statusLeitura=3),
        _lista(indicadorPagina=2),
        _lista(indicadorFavorito=2),
        _lista(indicadorPagina=1),  # página não-inicial sem ponteiro
        _lista(ponteiroPagina="1" * 25),
        _lista(cnpjReferencia="123"),
        {"servico": "MSGCONTRIBUINTE61", "indicadorPagina": 0},
        {"servico": "MSGDETALHAMENTO62", "isn": "12345678901", "confirmar_ciencia": True},
        {"servico": "MSGDETALHAMENTO62", "isn": "abc", "confirmar_ciencia": True},
        {"servico": "ANEXOSMSG65"},
        {"servico": "URLANEXOMSG66", "chave": "x"},
        {"servico": "URLANEXOMSG66", "chave": "x" * 501, "idVersao": "v"},
        {"servico": "URLANEXOMSG66", "chave": "x", "idVersao": "v" * 65},
        {"servico": "INNOVAMSG63", "isn": "1"},
    ],
)
async def test_consulta_fora_da_pagina_nao_sai(
    cliente, configuracao, pedido: dict[str, Any]
) -> None:
    tenant = await _pronto(cliente)
    assert (await _consultar(cliente, tenant, pedido)).status_code == 422
    assert _simulador(tenant).chamadas == []


async def test_queda_e_repeticao_da_leitura(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.servicos.caixa_postal.mensagens[CONTRIBUINTE] = [_mensagem(1)]
    simulador.falhar("INNOVAMSG63", 503)
    repetida = await _consultar(cliente, tenant, {"servico": "INNOVAMSG63"})
    assert repetida.status_code == 200, repetida.text
    assert [s for _, s in simulador.chamadas].count("INNOVAMSG63") == 2
    for _ in range(3):
        simulador.falhar("QTQMSG64", None)
    caida = await _consultar(cliente, tenant, {"servico": "QTQMSG64"})
    assert caida.status_code == 503
    assert caida.json()["codigo"] == "INTEGRA_CONTADOR_INACESSIVEL"


async def test_outro_tenant_nao_enxerga_mensagem_nem_ciencia_nem_trilha(
    cliente, configuracao, sessao_db
) -> None:
    tenant_a = await _pronto(cliente)
    _simulador(tenant_a).servicos.caixa_postal.mensagens[CONTRIBUINTE] = [_mensagem(5)]
    pedido = {"servico": "MSGDETALHAMENTO62", "isn": "0000000005", "confirmar_ciencia": True}
    assert (await _consultar(cliente, tenant_a, pedido)).status_code == 200
    sem_credencial = await _tenant(cliente)
    recusa = await _consultar(cliente, sem_credencial, pedido)
    assert recusa.json()["codigo"] == "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"
    tenant_b = await _pronto(cliente)
    propria = await _consultar(cliente, tenant_b, pedido)
    assert propria.json()["mensagens"][0]["codigo"] == "Erro-CAIXAPOSTAL-02"
    assert _simulador(tenant_b).servicos.caixa_postal.ciencias == set()
    do_b = await sessao_db.scalars(
        select(AuditoriaEvento).where(
            AuditoriaEvento.acao == "integra_contador.caixapostal.ciencia",
            AuditoriaEvento.tenant_id == uuid.UUID(tenant_b["id"]),
        )
    )
    # O pedido do B ficou na trilha do B, recusado e sem "registrada".
    assert [e.resultado for e in do_b] == ["solicitada", "recusada"]


# -- simulador, direto ---------------------------------------------------------------------------------------


def _sim() -> SimuladorIntegraContador:
    return SimuladorIntegraContador(
        consumer_key=CHAVE, consumer_secret=SEGREDO, contratante=CONTRATANTE
    )


def _codigo(acao: Any) -> tuple[int, str]:
    with pytest.raises(Recusa) as erro:
        acao()
    return erro.value.status, erro.value.codigo


def test_simulador_recusas_da_pagina_de_mensagens() -> None:
    sim = _sim()
    assert _codigo(lambda: sim._cx_listar(CONTRIBUINTE, {"statusLeitura": 3})) == (
        400,
        "EntradaIncorreta-CAIXAPOSTAL-08",
    )
    assert _codigo(
        lambda: sim._cx_listar(CONTRIBUINTE, {"statusLeitura": 0, "indicadorFavorito": 2})
    ) == (400, "EntradaIncorreta-CAIXAPOSTAL-07")
    assert _codigo(lambda: sim._cx_url(CONTRIBUINTE, {"chave": "x"})) == (
        400,
        "EntradaIncorreta-CAIXAPOSTAL-0C",
    )


def test_servicos_do_caixa_postal_no_catalogo() -> None:
    ids = {s.id_servico: s for s in catalogo.SERVICOS if s.id_sistema in ("CAIXAPOSTAL", "DTE")}
    assert set(ids) == {
        "MSGCONTRIBUINTE61",
        "MSGDETALHAMENTO62",
        "INNOVAMSG63",
        "QTQMSG64",
        "ANEXOSMSG65",
        "URLANEXOMSG66",
        "CONSULTASITUACAODTE111",
    }
    assert ids["INNOVAMSG63"].tipo is catalogo.TipoCaminho.MONITORAR
    assert {i for i, s in ids.items() if s.sequencial == 0} == catalogo.FORA_DO_CATALOGO
