"""Propriedades do destino de webhook (SSRF), dos cursores de paginação, do catálogo de rejeições e do hash de
idempotência.

SSRF (`app.webhooks.service`): para **todo** endereço IPv4, cada forma que o resolvedor do sistema aceita
(pontuada, inteiro decimal, hexadecimal, octal, partes encurtadas e IPv6 com IPv4 embutido) tem o mesmo desfecho
da forma canônica: aceita se e só se o endereço é global e não é multicast. Nome que resolve para endereço
interno é recusado na validação com DNS.

Cursores (`app.recebidos.repositorio` e `GET /v1/nfe/documentos`): o cursor emitido volta ao mesmo ponto, e texto
qualquer só produz o erro do contrato (`CursorInvalido`, `ValueError`), com NSU sempre em dígitos ASCII.

Catálogo de rejeições (`app.core.rejeicoes`): nenhum código ou modelo estoura a consulta; todo código catalogado é
achado pelos modelos da fonte dele, e a orientação nunca é inventada para código fora da fonte.

Idempotência (`app.core.idempotencia`, `app.contrato_v2.pedido`): a trava é um `bigint` determinístico e o hash
canônico do pedido não depende da ordem das chaves, mas muda quando um valor muda.
"""

from __future__ import annotations

import base64
import ipaddress
import random
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from app.api.v1.nfe_documentos import _codificar, _decodificar
from app.contrato_v2.numeracao import (
    CAMPOS_OPCIONAIS,
    CAMPOS_OPCIONAIS_DO_EMITENTE,
    CAMPOS_OPCIONAIS_DO_ITEM,
    CAMPOS_OPCIONAIS_DO_TOTAL,
    representacao_canonica,
)
from app.contrato_v2.pedido import hash_canonico
from app.core import rejeicoes
from app.core.idempotencia import identificador
from app.recebidos.repositorio import CursorInvalido, codificar_cursor, decodificar_cursor
from app.webhooks import service
from app.webhooks.service import ErroWebhook, validar_destino, validar_destino_resolvido
from hypothesis import example, given
from hypothesis import strategies as st

IPV4 = st.integers(0, 2**32 - 1).map(ipaddress.IPv4Address)


def _aceito(endereco: ipaddress.IPv4Address) -> bool:
    return endereco.is_global and not endereco.is_multicast


def _formas(endereco: ipaddress.IPv4Address) -> list[str]:
    a, b, c, d = endereco.packed
    inteiro = int(endereco)
    return [
        str(endereco),
        str(inteiro),
        hex(inteiro),
        f"0{inteiro:o}" if inteiro else "0",
        f"{a}.{(b << 16) | (c << 8) | d}",
        f"{a}.{b}.{(c << 8) | d}",
        f"{hex(a)}.{hex(b)}.{hex(c)}.{hex(d)}",
        f"0{a:o}.0{b:o}.0{c:o}.0{d:o}",
        f"[::ffff:{endereco}]",
    ]


class TestDestinoDeWebhook:
    @given(IPV4, st.sampled_from(["http", "https"]), st.sampled_from(["", ":8443", ":80"]))
    @example(ipaddress.IPv4Address("127.0.0.1"), "http", "")
    @example(ipaddress.IPv4Address("169.254.169.254"), "http", "")
    @example(ipaddress.IPv4Address("100.100.100.200"), "http", "")
    @example(ipaddress.IPv4Address("8.8.8.8"), "https", "")
    def test_toda_forma_do_endereco_tem_o_desfecho_da_forma_canonica(
        self, endereco: ipaddress.IPv4Address, esquema: str, porta: str
    ) -> None:
        for forma in _formas(endereco):
            url = f"{esquema}://{forma}{porta}/aviso"
            if _aceito(endereco):
                assert validar_destino(url) == url, url
            else:
                with pytest.raises(ErroWebhook):
                    validar_destino(url)

    @given(
        st.from_regex(r"[a-z][a-z0-9-]{0,20}\.(com|com\.br|io|net)", fullmatch=True),
        IPV4,
    )
    async def test_nome_que_resolve_para_interno_e_recusado(
        self, nome: str, resolvido: ipaddress.IPv4Address
    ) -> None:
        anterior = service.resolver_nome

        async def resolver(_host: str) -> list[str]:
            return [str(resolvido)]

        service.resolver_nome = resolver
        try:
            url = f"https://{nome}/aviso"
            assert validar_destino(url) == url
            if _aceito(resolvido):
                assert await validar_destino_resolvido(url) == url
            else:
                with pytest.raises(ErroWebhook):
                    await validar_destino_resolvido(url)
        finally:
            service.resolver_nome = anterior

    @given(st.text(max_size=80))
    def test_texto_qualquer_so_tem_dois_desfechos(self, url: str) -> None:
        try:
            validar_destino(url)
        except (ErroWebhook, ValueError):
            return


NSU = st.integers(0, 10**15 - 1).map(lambda n: f"{n:015d}")


class TestCursores:
    @given(NSU, st.uuids())
    def test_cursor_de_recebidos_volta_ao_mesmo_ponto(
        self, nsu: str, identificador_: uuid.UUID
    ) -> None:
        cursor = codificar_cursor(SimpleNamespace(nsu=nsu, id=identificador_))
        assert "=" not in cursor and cursor.isascii()
        assert decodificar_cursor(cursor) == (nsu, identificador_)

    @given(st.text(max_size=80))
    @example(base64.urlsafe_b64encode(f"{'٣' * 15}:{uuid.UUID(int=1)}".encode()).decode())
    def test_cursor_de_recebidos_qualquer_texto_so_da_o_erro_do_contrato(self, texto: str) -> None:
        try:
            nsu, _ = decodificar_cursor(texto)
        except CursorInvalido:
            return
        assert len(nsu) == 15 and nsu.isascii() and nsu.isdigit()

    @given(st.text(alphabet=st.characters(categories=["Nd"]), min_size=15, max_size=15), st.uuids())
    def test_nsu_com_digito_unicode_e_recusado(self, nsu: str, identificador_: uuid.UUID) -> None:
        """`isdigit()` aceita `٣`: quem barra o cursor forjado é a leitura em ASCII, e esta prova a mantém."""
        cursor = base64.urlsafe_b64encode(f"{nsu}:{identificador_}".encode()).decode()
        if nsu.isascii():
            assert decodificar_cursor(cursor) == (nsu, identificador_)
        else:
            with pytest.raises(CursorInvalido):
                decodificar_cursor(cursor)

    @given(st.datetimes(timezones=st.just(UTC)), st.uuids())
    def test_cursor_de_documentos_volta_ao_mesmo_ponto(
        self, criado: datetime, identificador_: uuid.UUID
    ) -> None:
        assert _decodificar(_codificar(criado, identificador_)) == (criado, identificador_)

    @given(st.text(max_size=80))
    @example(
        base64.urlsafe_b64encode(
            b"2026-01-01T00:00:00|00000000-0000-0000-0000-000000000001"
        ).decode()
    )
    @example(
        base64.urlsafe_b64encode(
            b"0001-01-01T00:00:00+14:00|00000000-0000-0000-0000-000000000001"
        ).decode()
    )
    def test_cursor_de_documentos_qualquer_texto_so_da_valueerror(self, texto: str) -> None:
        """Cursor sem fuso ou fora da faixa em UTC é forjado: antes passava daqui e o banco estourava (500)."""
        try:
            criado, _ = _decodificar(texto)
        except ValueError:
            return
        assert criado.tzinfo is UTC


MODELOS = ["55", "65", "57", "67", "58", "nfse-nacional"]


class TestCatalogoDeRejeicoes:
    @given(st.one_of(st.none(), st.sampled_from(MODELOS), st.text(max_size=8)), st.text(max_size=8))
    def test_nenhum_codigo_estoura_e_fora_da_fonte_nao_ganha_orientacao(
        self, modelo: str | None, cstat: str
    ) -> None:
        orientacao = rejeicoes.orientacao_de(modelo, cstat)
        achada = rejeicoes.buscar(modelo or "", cstat)
        assert (orientacao is None) is (achada is None)
        if achada is not None:
            assert orientacao == {
                "causa": achada.causa,
                "acao": achada.acao,
                "retentavel": achada.retentavel,
                "classe": achada.classe.nome,
                "fonte": achada.fonte,
            }

    @given(st.sampled_from(rejeicoes.listar()))
    def test_todo_codigo_catalogado_e_achado_pelos_modelos_da_fonte(
        self, rejeicao: rejeicoes.Rejeicao
    ) -> None:
        for modelo in rejeicao.modelos:
            assert rejeicoes.buscar(modelo, rejeicao.codigo) == rejeicao
            assert rejeicao in rejeicoes.listar(modelo=modelo)
            com = rejeicoes.com_orientacao(modelo, {"cStat": rejeicao.codigo, "xMotivo": "x"})
            assert com is not None and com["cStat"] == rejeicao.codigo
            assert com["orientacao"]["fonte"] == rejeicao.fonte
        outras = {m for m in MODELOS if rejeicoes.fonte_do_modelo(m) != rejeicao.fonte}
        for modelo in outras:
            assert rejeicoes.buscar(modelo, rejeicao.codigo) != rejeicao

    @given(st.dictionaries(st.sampled_from(["cStat", "xMotivo", "outro"]), st.text(max_size=5)))
    def test_com_orientacao_preserva_o_que_veio_da_autoridade(
        self, rejeicao: dict[str, str]
    ) -> None:
        resultado = rejeicoes.com_orientacao("55", rejeicao)
        assert resultado is not None
        assert {k: v for k, v in resultado.items() if k != "orientacao"} == rejeicao


def _composto(filhos: st.SearchStrategy[object]) -> st.SearchStrategy[object]:
    return st.lists(filhos, max_size=3) | st.dictionaries(st.text(max_size=5), filhos, max_size=3)


JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=10),
    _composto,
    max_leaves=10,
)


def _com_opcionais(opcionais: tuple[str, ...]) -> st.SearchStrategy[dict[str, object]]:
    return st.dictionaries(st.sampled_from(["serie", *opcionais]), JSON)


def _sem_nulos(dados: dict[str, object], opcionais: tuple[str, ...]) -> dict[str, object]:
    return {c: v for c, v in dados.items() if not (c in opcionais and v is None)}


class TestIdempotencia:
    @given(st.uuids(), st.text(max_size=64))
    def test_trava_e_bigint_deterministico_para_uuid_ou_texto(
        self, tenant: uuid.UUID, chave: str
    ) -> None:
        valor = identificador(tenant, chave)
        assert -(2**63) <= valor < 2**63
        assert valor == identificador(str(tenant), chave)

    @given(
        st.dictionaries(st.text(max_size=8), JSON, min_size=1, max_size=6),
        st.randoms(use_true_random=False),
    )
    def test_hash_canonico_nao_depende_da_ordem_das_chaves(
        self, dados: dict[str, object], aleatorio: random.Random
    ) -> None:
        chaves = list(dados)
        aleatorio.shuffle(chaves)
        assert hash_canonico(dados) == hash_canonico({k: dados[k] for k in chaves})

    @given(st.dictionaries(st.text(max_size=8), JSON, min_size=1, max_size=6), st.data())
    def test_hash_canonico_muda_quando_um_valor_muda(
        self, dados: dict[str, object], data: st.DataObject
    ) -> None:
        chave = data.draw(st.sampled_from(sorted(dados)))
        novo = data.draw(JSON.filter(lambda v: v != dados[chave]))
        assert hash_canonico(dados) != hash_canonico({**dados, chave: novo})

    @given(
        _com_opcionais(CAMPOS_OPCIONAIS),
        _com_opcionais(CAMPOS_OPCIONAIS_DO_EMITENTE),
        _com_opcionais(CAMPOS_OPCIONAIS_DO_TOTAL),
        st.lists(_com_opcionais(CAMPOS_OPCIONAIS_DO_ITEM), max_size=3),
    )
    def test_campo_opcional_ausente_ou_nulo_tem_o_mesmo_hash(
        self,
        dados: dict[str, object],
        emitente: dict[str, object],
        total: dict[str, object],
        itens: list[dict[str, object]],
    ) -> None:
        sem = {
            **_sem_nulos(dados, CAMPOS_OPCIONAIS),
            "emitente": _sem_nulos(emitente, CAMPOS_OPCIONAIS_DO_EMITENTE),
            "total": _sem_nulos(total, CAMPOS_OPCIONAIS_DO_TOTAL),
            "itens": [_sem_nulos(item, CAMPOS_OPCIONAIS_DO_ITEM) for item in itens],
        }
        com_nulos = {
            **dict.fromkeys(CAMPOS_OPCIONAIS),
            **sem,
            "emitente": {**dict.fromkeys(CAMPOS_OPCIONAIS_DO_EMITENTE), **sem["emitente"]},
            "total": {**dict.fromkeys(CAMPOS_OPCIONAIS_DO_TOTAL), **sem["total"]},
            "itens": [{**dict.fromkeys(CAMPOS_OPCIONAIS_DO_ITEM), **i} for i in sem["itens"]],
        }
        assert hash_canonico(representacao_canonica(com_nulos)) == hash_canonico(
            representacao_canonica(sem)
        )
