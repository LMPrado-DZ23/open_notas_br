"""Prévia e confirmação da importação em lote da NFS-e do `/v2`, com PostgreSQL real.

A prévia valida com o que a emissão unitária valida, e não emite, não numera e não usa a rede.
"""

from __future__ import annotations

import asyncio
import io
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.api.v2 import importacoes as rota
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import get_settings
from app.core.idempotencia import travar
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.importacao import Importacao, ImportacaoLinha
from app.db.models.invoice import Invoice, InvoiceEvent
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.tenant import Tenant
from app.importacao import servico, vagas
from fastapi import UploadFile
from sqlalchemy import delete, func, select, text, update

from tests.contrato_v2_nfse_comum import corpo
from tests.importacao_comum import (
    CPF,
    EMITENTE,
    MUNICIPAL,
    NACIONAL,
    arquivo,
    cab,
    confirmar,
    enviar,
    ler,
    linhas,
    nota,
    opcoes,
    previa,
    recusadas,
    referencia,
)
from tests.test_contrato_v2_nfse import (
    Sefin,
    _circuitos_limpos,
    _estrito,
    emitir,
    pronto,
    sefin,
    tenant,
)

__all__ = ["_circuitos_limpos", "_estrito", "pronto", "sefin", "tenant"]


async def _contar(sessao, tabela) -> int:
    return await sessao.scalar(select(func.count()).select_from(tabela)) or 0


def _erros(linha: dict[str, Any]) -> list[tuple[str, str | None]]:
    return [(e["codigo"], e["campo"]) for e in linha["erros"]]


async def test_previa_diz_por_linha_e_nao_emite_nem_numera_nem_usa_a_rede(
    cliente, pronto, sefin: Sefin, sessao_db
) -> None:
    boa = nota()
    saida = await previa(
        cliente,
        pronto,
        boa,
        nota(valor_servico="1.234", tomador_cpf="123"),
        nota(descricao=""),
        nota(valor_servico="10"),
    )
    assert [(linha["linha"], linha["situacao"]) for linha in saida["linhas"]] == [
        (2, "valida"),
        (3, "recusada"),
        (4, "recusada"),
        (5, "valida"),
    ]
    assert _erros(saida["linhas"][1]) == [
        ("PEDIDO_INVALIDO", "valor_servico"),
        ("PEDIDO_INVALIDO", "tomador_cpf"),
    ]
    assert saida["linhas"][2]["erros"] == [
        {"codigo": "PEDIDO_INVALIDO", "campo": "descricao", "motivo": "campo obrigatório"}
    ]
    assert (saida["total_linhas"], saida["validas"], saida["recusadas"]) == (4, 2, 2)
    assert saida["valor_total_cents"] == 15050 + 1000
    assert saida["situacoes"] == {"valida": 2, "recusada": 2} and saida["documentos"] == {}
    assert saida["estado"] == "previa" and saida["linhas"][0]["referencia"] == boa["referencia"]
    assert any("certificado" in item for item in saida["nao_conferido"])
    assert sefin.chamadas == {}
    for tabela in (DocumentoV2, Invoice, InvoiceEvent, NumeracaoIdentidade):
        assert await _contar(sessao_db, tabela) == 0
    config = await sessao_db.scalar(select(Tenant).where(Tenant.id == uuid.UUID(pronto["id"])))
    assert config is not None


async def test_previa_recusa_com_o_mesmo_codigo_da_emissao_unitaria(cliente, pronto, sefin) -> None:
    """Dígito verificador, competência futura e regra do leiaute: a mesma recusa, na coluna certa."""
    casos = {
        "tomador_cpf": (
            nota(tomador_cpf="11111111112"),
            {"documento__toma__CPF": "11111111112"},
        ),
        "aliquota_issqn": (
            nota(aliquota_issqn="5,5", codigo_nbs="101011100"),
            {"documento__valores__trib__tribMun__pAliq_ppm": 55000},
        ),
    }
    saida = await previa(cliente, pronto, *(caso for caso, _ in casos.values()))
    for linha, (coluna, (_, trocas)) in zip(saida["linhas"], casos.items(), strict=True):
        regime = {"opSimpNac": "3", "regApTribSN": "1", "regEspTrib": "0"}
        unitaria = await emitir(
            cliente,
            pronto,
            corpo(documento__valores__trib__totTrib=None, emitente__regTrib=regime, **trocas),
        )
        assert unitaria.status_code >= 400, unitaria.text
        assert linha["erros"][0]["codigo"] == unitaria.json()["codigo"], linha
        assert linha["erros"][0]["campo"] == coluna
        assert "11111111112" not in linha["erros"][0]["motivo"]


async def test_previa_pega_o_municipio_sem_configuracao(cliente, pronto) -> None:
    saida = await previa(cliente, pronto, nota(), emitente_municipio="2304400")
    assert _erros(saida["linhas"][0]) == [("PEDIDO_INVALIDO", None)]
    assert "2304400" in saida["linhas"][0]["erros"][0]["motivo"]


async def test_referencia_repetida_no_arquivo_recusa_todas_e_diz_onde(cliente, pronto) -> None:
    repetida = nota()
    saida = await previa(cliente, pronto, repetida, nota(), nota(referencia=repetida["referencia"]))
    assert [linha["situacao"] for linha in saida["linhas"]] == ["recusada", "valida", "recusada"]
    assert saida["linhas"][0]["erros"][0]["motivo"] == "repetida no arquivo, linhas 2, 4"
    assert saida["linhas"][0]["erros"][0]["campo"] == "referencia"


async def test_referencia_ja_emitida_e_reconhecida_ou_conflita(cliente, pronto, sefin) -> None:
    from tests.importacao_comum import confirmada, worker

    uma = nota()
    await confirmada(cliente, pronto, uma)
    assert await worker() == 1
    de_novo = await previa(cliente, pronto, uma, nota())
    assert [linha["ja_existia"] for linha in de_novo["linhas"]] == [True, False]
    assert de_novo["validas"] == 2
    outra = await previa(cliente, pronto, {**uma, "valor_servico": "1"})
    assert _erros(outra["linhas"][0]) == [("IDEMPOTENCIA_CONFLITO", None)]


async def test_referencia_com_o_registro_apagado_e_recusada_ja_na_previa(
    cliente, pronto, sefin, sessao_db
) -> None:
    """A mesma recusa da emissão unitária: a nota pode existir na autoridade, e não resta com o que comparar."""
    from tests.importacao_comum import confirmada, worker

    uma = nota()
    await confirmada(cliente, pronto, uma)
    assert await worker() == 1
    await sessao_db.execute(delete(DocumentoV2).where(DocumentoV2.referencia == uma["referencia"]))
    await sessao_db.commit()
    saida = await previa(cliente, pronto, uma, nota())
    assert _erros(saida["linhas"][0]) == [("IDEMPOTENCIA_CONFLITO", None)]
    assert saida["validas"] == 1


async def test_substitui_referencia_inexistente_e_recusada(cliente, pronto) -> None:
    saida = await previa(cliente, pronto, nota(substitui_referencia=referencia()))
    assert _erros(saida["linhas"][0]) == [("PEDIDO_INVALIDO", None)]


async def test_trava_da_referencia_anterior_ocupada_recusa_o_pedido_e_nao_a_linha(
    cliente, pronto, monkeypatch
) -> None:
    async def ocupada(*_a: object, **_k: object) -> None:
        raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO)

    monkeypatch.setattr(servico.nfse, "_conferir_anterior", ocupada)
    resposta = await enviar(cliente, pronto, arquivo(nota(substitui_referencia=referencia())))
    assert (resposta.status_code, resposta.json()["codigo"]) == (409, "IDEMPOTENCIA_EM_ANDAMENTO")


async def test_previa_solta_a_trava_da_referencia_anterior_antes_da_linha_seguinte(
    cliente, pronto, sessao_db, monkeypatch
) -> None:
    """A prévia de um arquivo grande não segura, linha após linha, a emissão unitária das referências que ele cita."""
    anterior = referencia()
    livres: list[bool] = []
    original = servico._conferir

    async def confere(db, tenant_, contexto, pedido, settings):
        if pedido.substitui_referencia is None:
            await travar(sessao_db, tenant_.id, f"{contexto.modelo}:{anterior}")
            await sessao_db.rollback()
            livres.append(True)
        else:
            await travar(db, tenant_.id, f"{contexto.modelo}:{anterior}")
            return False
        return await original(db, tenant_, contexto, pedido, settings)

    monkeypatch.setattr(servico, "_conferir", confere)
    saida = await previa(cliente, pronto, nota(substitui_referencia=anterior), nota())
    assert saida["validas"] == 2 and livres == [True]


async def test_linha_com_defeito_de_leitura_soma_os_outros_erros_sem_repetir_a_coluna(
    cliente, pronto
) -> None:
    uma = nota(tomador_nome="A\x01", tomador_cpf="1")
    saida = await previa(cliente, pronto, uma)
    assert sorted(c for _, c in _erros(saida["linhas"][0])) == ["tomador_cpf", "tomador_nome"]


# ------------------------------------------------------------------------------------------- laço de eventos


#: Conexões paradas com transação aberta: cada uma é uma vaga do pool que ninguém usa.
PRESAS = text(
    "SELECT count(*) FROM pg_stat_activity "
    "WHERE datname = current_database() AND state = 'idle in transaction' "
    "AND pid <> pg_backend_pid()"
)


async def test_a_api_responde_durante_o_trabalho_do_arquivo_inteiro(
    cliente, pronto, sessao_db, monkeypatch
) -> None:
    """Cada etapa só termina depois que outra requisição é atendida: no laço, travaria. E nenhuma segura conexão."""
    etapas = ("ler", "montar_pedido", "_hash_da_previa", "escrever")
    entrou = {nome: threading.Event() for nome in etapas}
    atendida = {nome: threading.Event() for nome in entrou}

    def espera(modulo: Any, nome: str) -> None:
        original = getattr(modulo, nome)

        def com_espera(*args: Any, **opcoes_: Any) -> Any:
            entrou[nome].set()
            assert atendida[nome].wait(20), f"{nome} rodou no laço de eventos"
            return original(*args, **opcoes_)

        monkeypatch.setattr(modulo, nome, com_espera)

    espera(servico.leitura, "ler")
    espera(servico, "montar_pedido")
    espera(servico, "_hash_da_previa")
    espera(servico.leitura, "escrever")

    async def atender(pedido: asyncio.Task[Any], *nomes: str) -> Any:
        for nome in nomes:
            async with asyncio.timeout(60):
                while not entrou[nome].is_set():
                    assert not pedido.done(), await pedido
                    await asyncio.sleep(0.01)
            assert (await cliente.get("/health/live")).status_code == 200
            presas = await sessao_db.scalar(PRESAS)
            await sessao_db.rollback()  # dentro da mesma transação o PostgreSQL repete o retrato
            assert presas == 0, f"{nome} com conexão do banco presa"
            atendida[nome].set()
        return await pedido

    envio = asyncio.create_task(enviar(cliente, pronto, arquivo(nota(), nota(valor_servico=""))))
    resposta = await atender(envio, *etapas[:3])
    assert resposta.status_code == 201
    csv_ = asyncio.create_task(ler(cliente, pronto, resposta.json(), "/recusadas"))
    assert (await atender(csv_, "escrever")).status_code == 200


async def test_leituras_ao_mesmo_tempo_tem_teto_e_nao_seguram_conexao(
    cliente, pronto, sessao_db, monkeypatch
) -> None:
    """Os envios além do teto esperam a vez sem conexão do banco presa e sem ocupar as threads dos outros."""
    solta, trava = threading.Event(), threading.Lock()
    agora, maximo = [0], [0]
    original = servico.leitura.ler

    def contada(*args: Any, **opcoes_: Any) -> Any:
        with trava:
            agora[0] += 1
            maximo[0] = max(maximo[0], agora[0])
        assert solta.wait(20)
        with trava:
            agora[0] -= 1
        return original(*args, **opcoes_)

    monkeypatch.setattr(servico.leitura, "ler", contada)
    quantos = 6
    monkeypatch.setattr(vagas, "POR_EMPRESA", quantos)
    envios = [asyncio.create_task(enviar(cliente, pronto, arquivo(nota()))) for _ in range(quantos)]
    async with asyncio.timeout(60):
        while (
            servico._LEITURAS._work_queue.qsize() < quantos - servico.LEITURAS_SIMULTANEAS
            or agora[0] < servico.LEITURAS_SIMULTANEAS
        ):
            await asyncio.sleep(0.01)
    assert await sessao_db.scalar(PRESAS) == 0
    # O envio a mais desta empresa é recusado na hora, sem esperar os outros nem ler o arquivo.
    cheia = await enviar(cliente, pronto, arquivo(nota()))
    assert (cheia.status_code, cheia.json()["codigo"]) == (429, "IMPORTACAO_FILA_CHEIA")
    assert cheia.headers["retry-after"] == str(vagas.REPETIR_EM_S)
    assert cheia.headers["x-request-id"] and cheia.json()["retryable"] is True
    solta.set()
    assert {r.status_code for r in await asyncio.gather(*envios)} == {201}
    assert maximo[0] == servico.LEITURAS_SIMULTANEAS
    await previa(cliente, pronto, nota())  # as vagas voltaram


def test_referencia_repetida_em_todas_as_linhas_custa_uma_passada() -> None:
    """Com o arquivo inteiro repetido, cada linha varria o arquivo todo para dizer onde."""

    class Contadas(dict[str, str]):
        lidas = 0

        def get(self, *args: Any) -> Any:
            Contadas.lidas += 1
            return super().get(*args)

    lidas = [servico.leitura.LinhaLida(n, Contadas(referencia="igual")) for n in range(2, 302)]
    servico._repetidas(lidas)
    assert Contadas.lidas <= 4 * len(lidas)
    assert all(
        li.erros[0]["motivo"] == "repetida no arquivo, linhas 2, 3, 4, 5, 6, 7, 8, 9, 10, 11"
        for li in lidas
    )


async def test_linhas_gravadas_em_blocos_ficam_todas(cliente, pronto, monkeypatch) -> None:
    monkeypatch.setattr(servico, "_POR_GRAVACAO", 2)
    uma = await previa(cliente, pronto, *(nota() for _ in range(5)))
    assert [li["linha"] for li in await linhas(cliente, pronto, uma)] == [2, 3, 4, 5, 6]


# ------------------------------------------------------------------------------------------- envio


async def test_campo_repetido_no_envio_e_recusado(cliente, pronto, sessao_db) -> None:
    """Dois arquivos no mesmo envio: um seria ignorado sem aviso."""
    parte = ("notas.csv", arquivo(nota()), "text/csv")
    resposta = await cliente.post(
        NACIONAL,
        files=[("arquivo", parte), ("arquivo", parte)],
        data=EMITENTE,
        headers=cab(pronto),
    )
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "PEDIDO_INVALIDO")
    assert "arquivo" in resposta.json()["detail"] and "um arquivo" in resposta.json()["detail"]
    resposta = await cliente.post(
        NACIONAL,
        files={"arquivo": parte},
        data={**EMITENTE, "ambiente": ["homologacao", "simulacao"]},
        headers=cab(pronto),
    )
    assert resposta.status_code == 422 and "ambiente" in resposta.json()["detail"]
    assert await _contar(sessao_db, Importacao) == 0


async def test_emitente_e_arquivo_invalidos(cliente, pronto, monkeypatch) -> None:
    resposta = await enviar(cliente, pronto, arquivo(nota()), emitente_simples="7")
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "PEDIDO_INVALIDO")
    assert resposta.json()["detalhes"][0]["campo"] == "emitente.regTrib.opSimpNac"
    for nome in ("a\x01.csv", "a" * 260 + ".csv"):
        with pytest.raises(ErroDeCliente) as erro:
            await rota._arquivo(UploadFile(io.BytesIO(b"x"), filename=nome))
        assert erro.value.codigo is CodigoErro.IMPORTACAO_ARQUIVO_INVALIDO
    monkeypatch.setattr(rota, "TAMANHO_MAXIMO", 10)
    resposta = await enviar(cliente, pronto, arquivo(nota()))
    assert (resposta.status_code, resposta.json()["codigo"]) == (413, "CORPO_GRANDE_DEMAIS")


async def test_ambiente_e_escopo_iguais_aos_da_emissao(cliente, pronto, app_teste) -> None:
    app_teste.dependency_overrides[get_settings] = lambda: opcoes(simulacao_fiscal_habilitada=False)
    for ambiente, codigo in (
        ("producao", "AMBIENTE_PRODUCAO_NAO_HABILITADO"),
        ("simulacao", "SIMULACAO_FISCAL_DESABILITADA"),
    ):
        resposta = await enviar(cliente, pronto, arquivo(nota()), ambiente=ambiente)
        assert resposta.json()["codigo"] == codigo, resposta.text
    leitura = await cliente.post(
        "/v1/me/rotacionar-chave", json={"escopos": ["leitura"]}, headers=cab(pronto)
    )
    resposta = await enviar(cliente, {"api_key": leitura.json()["api_key"]}, arquivo(nota()))
    assert resposta.status_code == 403


async def test_limite_de_importacoes_abertas_e_a_vencida_nao_conta(
    cliente, pronto, app_teste, sessao_db
) -> None:
    app_teste.dependency_overrides[get_settings] = lambda: opcoes(
        importacao_max_abertas_por_tenant=1
    )
    await previa(cliente, pronto, nota())
    cheia = await enviar(cliente, pronto, arquivo(nota()))
    assert (cheia.status_code, cheia.json()["codigo"]) == (429, "IMPORTACAO_LIMITE")
    await sessao_db.execute(update(Importacao).values(expira_em=datetime.now(UTC)))
    await sessao_db.commit()
    await previa(cliente, pronto, nota())


# ------------------------------------------------------------------------------------------- confirmação


async def test_confirmacao_vale_uma_vez_e_cita_o_hash(cliente, pronto, sessao_db) -> None:
    uma = await previa(cliente, pronto, nota(), nota(valor_servico=""))
    errada = await confirmar(cliente, pronto, uma, hash_previa="0" * 64)
    assert (errada.status_code, errada.json()["codigo"]) == (409, "IMPORTACAO_HASH_DIVERGENTE")
    certa = await confirmar(cliente, pronto, uma)
    assert certa.status_code == 202, certa.text
    assert certa.json()["estado"] == "confirmada"
    assert certa.json()["situacoes"] == {"na_fila": 1, "recusada": 1}
    for _ in range(2):
        repetida = await confirmar(cliente, pronto, uma)
        assert (repetida.status_code, repetida.json()["codigo"]) == (
            409,
            "IMPORTACAO_JA_CONFIRMADA",
        )
    acoes = list(
        await sessao_db.scalars(
            select(AuditoriaEvento.acao).where(AuditoriaEvento.recurso_tipo == "importacao")
        )
    )
    assert sorted(acoes) == ["importacao.confirmar", "importacao.previa"]


async def test_duas_confirmacoes_ao_mesmo_tempo_so_uma_vale(cliente, pronto) -> None:
    uma = await previa(cliente, pronto, nota())
    respostas = await asyncio.gather(*(confirmar(cliente, pronto, uma) for _ in range(4)))
    assert sorted(r.status_code for r in respostas) == [202, 409, 409, 409]


async def test_a_segunda_confirmacao_espera_a_primeira_gravar(cliente, pronto, sessao_db) -> None:
    """A primeira ainda não fez commit: a segunda fica na trava da importação e, solta, a vê confirmada."""
    uma = await previa(cliente, pronto, nota())
    dono = await sessao_db.get(Tenant, uuid.UUID(pronto["id"]))
    await servico.confirmar(
        sessao_db, dono, None, uma["modelo"], uuid.UUID(uma["id"]), uma["hash_previa"], opcoes()
    )
    segunda = asyncio.create_task(confirmar(cliente, pronto, uma))
    await asyncio.sleep(0.5)
    assert not segunda.done()
    await sessao_db.commit()
    resposta = await segunda
    assert (resposta.status_code, resposta.json()["codigo"]) == (409, "IMPORTACAO_JA_CONFIRMADA")


async def test_chave_sem_escopo_declarado_recebe_a_recusa_da_emissao(
    cliente, pronto, sessao_db
) -> None:
    await sessao_db.execute(update(Tenant).values(api_key_escopos=None))
    await sessao_db.commit()
    unitaria = await emitir(cliente, pronto, corpo())
    em_lote = await enviar(cliente, pronto, arquivo(nota()))
    assert unitaria.status_code == em_lote.status_code == 403, unitaria.text
    assert unitaria.json()["codigo"] == em_lote.json()["codigo"]


async def test_previa_vencida_ou_sem_linha_valida_nao_confirma(cliente, pronto, sessao_db) -> None:
    sem = await previa(cliente, pronto, nota(valor_servico="0"))
    assert sem["validas"] == 0
    resposta = await confirmar(cliente, pronto, sem)
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "IMPORTACAO_SEM_LINHA_VALIDA")
    uma = await previa(cliente, pronto, nota())
    await sessao_db.execute(
        update(Importacao).values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
    )
    await sessao_db.commit()
    resposta = await confirmar(cliente, pronto, uma)
    assert (resposta.status_code, resposta.json()["codigo"]) == (410, "IMPORTACAO_EXPIRADA")
    assert (await ler(cliente, pronto, uma, "/recusadas")).status_code == 410


async def test_hash_da_previa_depende_do_que_foi_mostrado(cliente, pronto) -> None:
    uma = nota()
    primeira = await previa(cliente, pronto, uma)
    igual = await previa(cliente, pronto, uma)
    outra = await previa(cliente, pronto, {**uma, "valor_servico": "150,51"})
    emitente = await previa(cliente, pronto, uma, emitente_inscricao_municipal="123")
    assert primeira["hash_previa"] == igual["hash_previa"]
    assert len({primeira["hash_previa"], outra["hash_previa"], emitente["hash_previa"]}) == 3


# ------------------------------------------------------------------------------------------- leitura


async def test_linhas_paginadas_e_filtradas(cliente, pronto) -> None:
    uma = await previa(cliente, pronto, nota(), nota(valor_servico=""), nota())
    assert [
        li["linha"] for li in await linhas(cliente, pronto, uma, "?limite=1&deslocamento=1")
    ] == [3]
    corpo_ = (await ler(cliente, pronto, uma, "/linhas?situacao=valida&limite=1")).json()
    assert (corpo_["total"], [li["linha"] for li in corpo_["itens"]]) == (2, [2])
    assert (await ler(cliente, pronto, uma, "/linhas")).json()["total"] == 3
    assert (await ler(cliente, pronto, uma, "/linhas?situacao=enviada")).json()["total"] == 0


async def test_csv_das_recusadas_volta_corrigido(cliente, pronto) -> None:
    """O arquivo baixado, corrigido e reenviado mantém a referência e o texto que a planilha leria como fórmula."""
    ruim = nota(valor_servico="1.234", descricao="=HYPERLINK(1)", tomador_nome='+Ana; "B"')
    uma = await previa(cliente, pronto, nota(), ruim)
    (linha,) = await recusadas(cliente, pronto, uma)
    assert linha["descricao"] == "'=HYPERLINK(1)" and linha["tomador_nome"].startswith("'+Ana")
    assert (linha["recusa_linha"], linha["recusa_codigo"], linha["recusa_campo"]) == (
        "3",
        "PEDIDO_INVALIDO",
        "valor_servico",
    )
    assert linha["recusa_motivo"].startswith("número ambíguo")
    corrigida = {**linha, "valor_servico": "1234"}
    nova = await previa(cliente, pronto, corrigida)
    assert nova["validas"] == 1 and nova["linhas"][0]["referencia"] == ruim["referencia"]
    assert nova["colunas_ignoradas"] == [
        "recusa_linha",
        "recusa_codigo",
        "recusa_campo",
        "recusa_motivo",
    ]


async def test_csv_das_recusadas_nao_repete_a_coluna_de_substituicao(cliente, pronto) -> None:
    ruim = nota(substitui_referencia="", valor_servico="")
    uma = await previa(cliente, pronto, ruim)
    resposta = await ler(cliente, pronto, uma, "/recusadas")
    cabecalho = resposta.content.decode("utf-8-sig").splitlines()[0]
    assert cabecalho.count("substitui_referencia") == 1


async def test_importacao_de_outro_modelo_ou_inexistente_da_404(cliente, pronto) -> None:
    uma = await previa(cliente, pronto, nota())
    for caminho in (f"{MUNICIPAL}/{uma['id']}", f"{NACIONAL}/{uuid.uuid4()}"):
        resposta = await cliente.get(caminho, headers=cab(pronto))
        assert (resposta.status_code, resposta.json()["codigo"]) == (
            404,
            "IMPORTACAO_NAO_ENCONTRADA",
        )


async def test_dado_do_tomador_nao_vai_ao_log_nem_a_trilha(
    cliente, pronto, caplog, sessao_db
) -> None:
    caplog.set_level("DEBUG")
    uma = await previa(cliente, pronto, nota(tomador_nome="Fulana Sigilosa"))
    await recusadas(cliente, pronto, uma)
    assert "Sigilosa" not in caplog.text.replace("INSERT", "") and CPF not in caplog.text
    eventos = list(
        await sessao_db.scalars(
            select(AuditoriaEvento).where(AuditoriaEvento.recurso_tipo == "importacao")
        )
    )
    assert {e.acao for e in eventos} == {"importacao.previa", "importacao.baixar_recusadas"}
    assert "Sigilosa" not in str([e.detalhe for e in eventos])


# ------------------------------------------------------------------------------------------- regras puras


def test_erros_do_contrato_por_coluna() -> None:
    exc = ErroDeCliente(
        CodigoErro.TRIBUTO_INCONSISTENTE,
        detalhe="veja",
        detalhes=[
            {"regra": "E1", "tag": "cNBS", "motivo": "falta"},
            {"campo": "documento.dCompet"},
            {"tag": "vPis", "esperado": 1, "recebido": 2},
            {"sem": "campo"},
        ],
    )
    assert servico.erros_do_contrato(exc) == [
        {"codigo": "TRIBUTO_INCONSISTENTE", "campo": "codigo_nbs", "motivo": "E1: falta"},
        {"codigo": "TRIBUTO_INCONSISTENTE", "campo": "data_competencia", "motivo": "veja"},
        {
            "codigo": "TRIBUTO_INCONSISTENTE",
            "campo": "pis_valor",
            "motivo": "esperado 1, recebido 2",
        },
    ]
    sem = ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe="x")
    assert servico.erros_do_contrato(sem) == [
        {"codigo": "PEDIDO_INVALIDO", "campo": None, "motivo": "x"}
    ]


async def test_linha_guarda_o_hash_da_emissao_unitaria(cliente, pronto, sessao_db) -> None:
    uma = nota()
    await previa(cliente, pronto, uma)
    linha = await sessao_db.scalar(select(ImportacaoLinha))
    contexto = servico.Contexto.de(await sessao_db.scalar(select(Importacao)))
    pedido, erros = servico.montar_pedido(contexto, uma)
    assert erros == [] and pedido is not None
    assert linha.hash_pedido == servico.nfse.hash_do_pedido(pedido)
