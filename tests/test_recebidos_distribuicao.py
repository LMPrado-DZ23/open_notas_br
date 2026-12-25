"""Distribuição DF-e da NF-e no escopo por interessado (`app.recebidos.distribuicao`, motor da NF-e), com PostgreSQL real.

O que se prova, contra respostas sintéticas validadas no XSD oficial (`tests/recebidos_comum.py`):

- **NSU contínuo**: o `distNSU` sai do `ultimo_nsu` gravado; o controle só anda para frente — `ultNSU` menor que
  o pedido (o 137 do Exemplo 2 da NT) não o faz voltar; o `ultNSU` do 656, adiante, é o ponto de retomada;
- **espera persistida** (NT 2014.002 v1.40 §3.5 e §3.11.4): 137, `ultNSU == maxNSU` e 656 gravam uma hora; a
  chamada dentro da espera é recusada **sem tocar o transporte**; o `consNSU` de lacuna só passa na espera de
  "sem documentos";
- **sem duplicata** por NSU e por chave; **sem lacuna** silenciosa: NSU que falta ou que veio fora do XSD vira
  lacuna, e o `consNSU` a fecha;
- **retomada após falha no meio do lote**: nada fica, o controle não anda, e o mesmo pedido grava tudo uma vez;
- **concorrência**: duas sincronizações simultâneas do mesmo interessado, em **dois contextos de banco**, não
  duplicam documento nem regridem o NSU;
- **escopo**: tenant, interessado e ambiente não se misturam.

Nada fala com a SEFAZ: o transporte é dublê.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.db.models.distribuicao_dfe import DistribuicaoDfeControle, DistribuicaoDfeDocumento
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.tenant import Tenant
from app.nfe.transporte import ClienteSefaz
from app.recebidos import distribuicao as servico
from app.recebidos.distribuicao_nfe import MOTOR
from app.recebidos.repositorio import Escopo
from lxml import etree
from sqlalchemy import func, select

from tests.recebidos_comum import (
    CNPJ_INTERESSADO,
    NS,
    URL_DIST_HOMOLOGACAO,
    chave,
    envelope,
    nota_completa,
    proc_evento,
    res_evento,
    res_nfe,
    ret_dist,
    zipado,
)

AGORA = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
#: Uma hora contada da resposta, mais a folga de 2 minutos.
ESPERA = timedelta(hours=1, minutes=2)


class _Duble:
    """Transporte que devolve as respostas na ordem e guarda o que recebeu."""

    def __init__(self, *respostas: bytes) -> None:
        self.respostas = list(respostas)
        self.pedidos: list[bytes] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        assert url == URL_DIST_HOMOLOGACAO
        self.pedidos.append(corpo)
        return self.respostas.pop(0)

    def nsu_pedido(self, indice: int = -1) -> tuple[str, str]:
        raiz = etree.fromstring(self.pedidos[indice])
        dist = raiz.findtext(f".//{{{NS}}}ultNSU")
        return (
            ("distNSU", dist) if dist is not None else ("consNSU", raiz.findtext(f".//{{{NS}}}NSU"))
        )


def _escopo(tenant_id: uuid.UUID, *, cnpj: str = CNPJ_INTERESSADO, ambiente: str = "2") -> Escopo:
    return Escopo(tenant_id=tenant_id, cnpj=cnpj, ambiente=ambiente)


async def _sincronizar(sessao, escopo, duble, *, agora=AGORA, nsu=None):
    resumo = await servico.sincronizar(
        sessao,
        escopo,
        motor=MOTOR,
        url=URL_DIST_HOMOLOGACAO,
        cliente=ClienteSefaz(duble),
        agora=agora,
        nsu=nsu,
    )
    await sessao.commit()
    return resumo


async def _nsus(sessao, tenant_id) -> list[str]:
    resultado = await sessao.execute(
        select(DistribuicaoDfeDocumento.nsu)
        .where(DistribuicaoDfeDocumento.tenant_id == tenant_id)
        .order_by(DistribuicaoDfeDocumento.nsu)
    )
    return list(resultado.scalars())


async def _recebidos(sessao, tenant_id) -> list[DocumentoRecebido]:
    sessao.expire_all()
    resultado = await sessao.execute(
        select(DocumentoRecebido)
        .where(DocumentoRecebido.tenant_id == tenant_id)
        .order_by(DocumentoRecebido.chave)
    )
    return list(resultado.scalars())


def _n(*numeros: int) -> list[str]:
    return [f"{numero:015d}" for numero in numeros]


class TestNsuContinuo:
    async def test_primeira_consulta_parte_do_zero_e_a_seguinte_do_ultnsu_devolvido(
        self, sessao_db, tenant_id
    ) -> None:
        c1, c2 = chave(1), chave(2)
        duble = _Duble(
            ret_dist("138", ult=2, maximo=5, docs=((1, res_nfe(c1)), (2, res_nfe(c2)))),
            ret_dist("138", ult=3, maximo=5, docs=((3, res_evento(c1)),)),
        )
        primeiro = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        segundo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)

        assert duble.nsu_pedido(0) == ("distNSU", "0" * 15)
        assert duble.nsu_pedido(1) == ("distNSU", f"{2:015d}")
        assert (primeiro.gravados, primeiro.documentos_novos, primeiro.deve_continuar) == (
            2,
            2,
            True,
        )
        assert (segundo.ultimo_nsu, segundo.max_nsu) == (f"{3:015d}", f"{5:015d}")
        assert segundo.documentos_atualizados == 1, "o cancelamento atualiza a linha da chave"
        assert segundo.proxima_consulta_em is None and segundo.lacunas == ()
        linhas = await _recebidos(sessao_db, tenant_id)
        assert [(linha.chave, linha.situacao, linha.nsu) for linha in linhas] == [
            (c1, "cancelada", f"{3:015d}"),
            (c2, "autorizada", f"{2:015d}"),
        ]

    async def test_ultnsu_menor_que_o_pedido_nao_faz_o_controle_voltar(
        self, sessao_db, tenant_id
    ) -> None:
        """Exemplo 2 da NT (§5): o 137 vem com `ultNSU` zerado. O NSU gravado não regride."""
        duble = _Duble(
            ret_dist("138", ult=4, maximo=9, docs=((4, res_nfe(chave(4))),)),
            ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"),
        )
        await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)

        assert (resumo.ultimo_nsu, resumo.max_nsu) == (f"{4:015d}", f"{4:015d}")
        assert resumo.motivo_espera == servico.SEM_DOCUMENTOS

    async def test_rejeicao_nao_mexe_no_nsu(self, sessao_db, tenant_id) -> None:
        duble = _Duble(
            ret_dist("138", ult=2, maximo=9, docs=((2, res_nfe(chave(2))),)),
            ret_dist("589", ult=0, maximo=0, motivo="Rejeicao: NSU superior ao maior NSU"),
        )
        await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)

        assert (resumo.cstat, resumo.ultimo_nsu, resumo.gravados) == ("589", f"{2:015d}", 0)
        controle = await servico.ler_controle(sessao_db, _escopo(tenant_id))
        assert controle is not None and controle.ultimo_cstat == "589"


class TestEsperaPersistida:
    async def test_137_grava_uma_hora_e_barra_o_distnsu_sem_tocar_o_transporte(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"))
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert resumo.proxima_consulta_em == AGORA + ESPERA
        assert resumo.motivo_espera == servico.SEM_DOCUMENTOS and not resumo.deve_continuar

        with pytest.raises(servico.EmEspera) as erro:
            await _sincronizar(
                sessao_db, _escopo(tenant_id), duble, agora=AGORA + timedelta(minutes=59)
            )
        assert erro.value.ate == AGORA + ESPERA and erro.value.motivo == servico.SEM_DOCUMENTOS
        assert len(duble.pedidos) == 1, "a recusa é local: o transporte não foi chamado"

    async def test_ultnsu_igual_ao_maxnsu_com_documento_tambem_espera(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(ret_dist("138", ult=1, maximo=1, docs=((1, res_nfe(chave(1))),)))
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert (resumo.proxima_consulta_em, resumo.motivo_espera) == (
            AGORA + ESPERA,
            servico.SEM_DOCUMENTOS,
        )

    async def test_passada_a_hora_a_consulta_sai_e_a_espera_se_desfaz(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(
            ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"),
            ret_dist("138", ult=1, maximo=3, docs=((1, res_nfe(chave(1))),)),
        )
        await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble, agora=AGORA + ESPERA)
        assert resumo.proxima_consulta_em is None and resumo.motivo_espera is None
        assert resumo.deve_continuar

    async def test_656_barra_todos_os_modos_e_retoma_do_ultnsu_dele(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(
            ret_dist("138", ult=1, maximo=9, docs=((1, res_nfe(chave(1))),)),
            ret_dist("656", ult=7, maximo=9, motivo="Rejeicao: Consumo Indevido"),
        )
        await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        # NT 2014.002 §3.11.4.1: o ultNSU do 656 é o ponto de retomada; o intervalo 2-7 fica registrado.
        assert (resumo.cstat, resumo.ultimo_nsu, resumo.ultimo_nsu_do_an) == (
            "656",
            f"{7:015d}",
            f"{7:015d}",
        )
        assert resumo.intervalos_pulados == ({"de": f"{2:015d}", "ate": f"{7:015d}"},)
        assert resumo.motivo_espera == servico.CONSUMO_INDEVIDO

        for nsu in (None, "5"):
            with pytest.raises(servico.EmEspera, match="consumo_indevido"):
                await _sincronizar(sessao_db, _escopo(tenant_id), duble, nsu=nsu)
        assert len(duble.pedidos) == 2

    async def test_consnsu_de_lacuna_passa_na_espera_de_sem_documentos(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(
            ret_dist("138", ult=3, maximo=3, docs=((1, res_nfe(chave(1))), (3, res_nfe(chave(3))))),
            ret_dist("138", ult=3, maximo=3, docs=((2, res_nfe(chave(2))),)),
        )
        primeiro = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert primeiro.lacunas == tuple(_n(2)) and primeiro.motivo_espera == servico.SEM_DOCUMENTOS

        fechada = await _sincronizar(sessao_db, _escopo(tenant_id), duble, nsu="2")
        assert duble.nsu_pedido() == ("consNSU", f"{2:015d}")
        assert (fechada.modo, fechada.lacunas, fechada.gravados) == ("consNSU", (), 1)
        assert fechada.proxima_consulta_em == AGORA + ESPERA, "o consNSU não desfaz a espera"


class TestSemDuplicataSemLacuna:
    async def test_repetir_o_mesmo_lote_nao_duplica(self, sessao_db, tenant_id) -> None:
        lote = ret_dist(
            "138", ult=2, maximo=5, docs=((1, res_nfe(chave(1))), (2, res_nfe(chave(2))))
        )
        await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(lote))
        # Outro tenant? Não: o mesmo escopo, com o controle voltado à mão para pedir o mesmo intervalo.
        controle = await servico.ler_controle(sessao_db, _escopo(tenant_id))
        assert controle is not None
        controle.ultimo_nsu = "0" * 15
        await sessao_db.commit()

        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(lote))
        assert (resumo.gravados, resumo.repetidos, resumo.documentos_novos) == (0, 2, 0)
        assert await _nsus(sessao_db, tenant_id) == _n(1, 2)
        assert len(await _recebidos(sessao_db, tenant_id)) == 2

    async def test_documento_fora_do_xsd_ou_ilegivel_vira_lacuna_e_nao_entra(
        self, sessao_db, tenant_id
    ) -> None:
        fora_do_xsd = zipado(
            f'<resNFe xmlns="{NS}" versao="1.01"><chNFe>1</chNFe></resNFe>'.encode()
        )
        lote = ret_dist(
            "138",
            ult=4,
            maximo=4,
            docs=((1, res_nfe(chave(1))),),
            brutos=((2, "resNFe_v1.01.xsd", fora_do_xsd), (3, "resNFe_v1.01.xsd", "bm90LWd6aXA=")),
        )
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(lote))

        assert resumo.recusados == tuple(_n(2, 3)), "o ilegível também conta como recusado"
        assert resumo.lacunas == tuple(_n(2, 3, 4))
        assert await _nsus(sessao_db, tenant_id) == _n(1)

    async def test_consnsu_com_137_fecha_a_lacuna_e_com_documento_invalido_nao(
        self, sessao_db, tenant_id
    ) -> None:
        invalido = zipado(f'<resNFe xmlns="{NS}" versao="1.01"/>'.encode())
        duble = _Duble(
            ret_dist("138", ult=3, maximo=9, docs=((3, res_nfe(chave(3))),)),
            ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"),
            ret_dist("138", ult=0, maximo=0, brutos=((2, "resNFe_v1.01.xsd", invalido),)),
        )
        await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert (await servico.ler_controle(sessao_db, _escopo(tenant_id))).lacunas == []  # type: ignore[union-attr]

        # Primeira consulta: o trecho antes do primeiro NSU entregue não é lacuna (§3.5). Abre-se uma à mão.
        controle = await servico.ler_controle(sessao_db, _escopo(tenant_id))
        assert controle is not None
        controle.lacunas = _n(1, 2)
        await sessao_db.commit()

        fechada = await _sincronizar(sessao_db, _escopo(tenant_id), duble, nsu="1")
        assert fechada.lacunas == tuple(_n(2))
        continua = await _sincronizar(sessao_db, _escopo(tenant_id), duble, nsu="2")
        assert continua.recusados == tuple(_n(2)) and continua.lacunas == tuple(_n(2))

    async def test_completo_depois_do_resumo_atualiza_a_mesma_linha(
        self, sessao_db, tenant_id
    ) -> None:
        chave_nfe, proc = nota_completa()
        duble = _Duble(
            ret_dist("138", ult=1, maximo=5, docs=((1, res_nfe(chave_nfe, valor="100.00")),)),
            ret_dist("138", ult=2, maximo=5, docs=((2, proc),)),
            ret_dist("138", ult=3, maximo=5, docs=((3, res_nfe(chave_nfe, valor="100.00")),)),
        )
        for _ in range(3):
            await _sincronizar(sessao_db, _escopo(tenant_id), duble)

        linhas = await _recebidos(sessao_db, tenant_id)
        assert len(linhas) == 1
        linha = linhas[0]
        assert (linha.tipo, linha.nsu, linha.situacao) == ("completo", f"{3:015d}", "autorizada")
        assert linha.xml_completo == proc.decode() and linha.xml_resumo is not None
        assert linha.emitente_nome == "Emitente Teste", "campos da nota completa, não do resumo"

    async def test_resumo_mais_novo_atualiza_e_cancelada_nao_volta(
        self, sessao_db, tenant_id
    ) -> None:
        c1 = chave(1)
        duble = _Duble(
            ret_dist("138", ult=1, maximo=9, docs=((1, res_nfe(c1, valor="10.00")),)),
            ret_dist("138", ult=2, maximo=9, docs=((2, res_nfe(c1, valor="20.00", situacao="3")),)),
            ret_dist("138", ult=3, maximo=9, docs=((3, res_nfe(c1, valor="30.00")),)),
        )
        for _ in range(3):
            await _sincronizar(sessao_db, _escopo(tenant_id), duble)

        (linha,) = await _recebidos(sessao_db, tenant_id)
        assert (str(linha.valor), linha.situacao) == ("30.00", "cancelada")

    async def test_evento_sem_linha_ou_sem_efeito_fica_so_na_distribuicao(
        self, sessao_db, tenant_id
    ) -> None:
        sem_linha, com_linha = chave(1), chave(2)
        lote = ret_dist(
            "138",
            ult=4,
            maximo=9,
            docs=(
                (1, res_evento(sem_linha)),
                (2, res_nfe(com_linha)),
                (3, proc_evento(com_linha, tipo="110110")),
                (4, proc_evento(com_linha, tipo="110111", cstat="573")),
            ),
        )
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(lote))

        assert (resumo.gravados, resumo.documentos_novos, resumo.documentos_atualizados) == (
            4,
            1,
            0,
        )
        (linha,) = await _recebidos(sessao_db, tenant_id)
        assert linha.situacao == "autorizada", "cancelamento sem registro (573) não cancela"


class TestLoteRecusado:
    @pytest.mark.parametrize(
        ("retorno", "mensagem"),
        [
            (
                ret_dist(
                    "138", ult=3, maximo=3, docs=((2, res_nfe(chave(2))), (1, res_nfe(chave(1))))
                ),
                "ordem",
            ),
            (ret_dist("138", ult=3, maximo=9, docs=((5, res_nfe(chave(5))),)), "fora de"),
            (
                ret_dist("137", ult=60, maximo=60, motivo="Nenhum documento localizado"),
                "cabe num lote",
            ),
            (
                ret_dist(
                    "138", ult=1, maximo=1, brutos=((None, "resNFe_v1.01.xsd", zipado(b"<x/>")),)
                ),
                "sem NSU",
            ),
        ],
    )
    async def test_lote_incoerente_nao_grava_nada(
        self, sessao_db, tenant_id, retorno, mensagem
    ) -> None:
        with pytest.raises(servico.LoteIncoerente, match=mensagem):
            await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(retorno))
        await sessao_db.rollback()
        assert await _nsus(sessao_db, tenant_id) == []
        linha = await servico.ler_controle(sessao_db, _escopo(tenant_id))
        # Do lote recusado só fica a espera que o próprio 137 criou.
        assert (linha is not None) == (mensagem == "cabe num lote")
        if linha is not None:
            assert (int(linha.ultimo_nsu), linha.lacunas, linha.consultado_em) == (0, [], None)
            assert linha.motivo_espera == "sem_documentos"

    async def test_consnsu_que_devolve_outro_nsu_e_recusado(self, sessao_db, tenant_id) -> None:
        duble = _Duble(ret_dist("138", ult=0, maximo=0, docs=((8, res_nfe(chave(8))),)))
        with pytest.raises(servico.LoteIncoerente, match="consNSU"):
            await _sincronizar(sessao_db, _escopo(tenant_id), duble, nsu="7")

    async def test_retorno_fora_do_xsd_nao_grava_nada(self, sessao_db, tenant_id) -> None:
        resposta = envelope(f'<retDistDFeInt xmlns="{NS}" versao="1.01"/>'.encode())
        with pytest.raises(servico.RetornoForaDoLeiaute, match="schema"):
            await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(resposta))
        await sessao_db.rollback()
        assert await servico.ler_controle(sessao_db, _escopo(tenant_id)) is None


class TestRetomada:
    async def test_falha_no_meio_do_lote_nao_deixa_nada_e_o_mesmo_pedido_grava_tudo(
        self, sessao_db, tenant_id, monkeypatch
    ) -> None:
        lote = ret_dist(
            "138",
            ult=4,
            maximo=8,
            docs=tuple((numero, res_nfe(chave(numero))) for numero in (1, 2, 3, 4)),
        )
        inseridos: list[str] = []
        original = sessao_db.add

        def add_que_cai_no_terceiro(objeto):
            if isinstance(objeto, DistribuicaoDfeDocumento):
                inseridos.append(objeto.nsu)
                if len(inseridos) == 3:
                    raise RuntimeError("queda do banco no meio do lote")
            return original(objeto)

        monkeypatch.setattr(sessao_db, "add", add_que_cai_no_terceiro)
        with pytest.raises(RuntimeError, match="meio do lote"):
            await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(lote))
        await sessao_db.rollback()
        monkeypatch.setattr(sessao_db, "add", original)

        assert inseridos == _n(1, 2, 3), (
            "a falha foi mesmo no meio: dois já tinham entrado na sessão"
        )
        assert await _nsus(sessao_db, tenant_id) == []
        assert await _recebidos(sessao_db, tenant_id) == []
        assert await servico.ler_controle(sessao_db, _escopo(tenant_id)) is None

        duble = _Duble(lote)
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert duble.nsu_pedido() == ("distNSU", "0" * 15), "a retomada pede o mesmo lote"
        assert (resumo.gravados, resumo.ultimo_nsu) == (4, f"{4:015d}")
        assert await _nsus(sessao_db, tenant_id) == _n(1, 2, 3, 4)


class _AutorizadorFalso:
    """AN de mentira: serve os NSUs de `base` a partir do `ultNSU` pedido, `por_lote` de cada vez.

    Cede o laço de eventos antes de responder: é o que faz duas sincronizações se intercalarem de verdade.
    """

    def __init__(self, base: dict[int, bytes], *, por_lote: int) -> None:
        self.base = base
        self.por_lote = por_lote
        self.pedidos: list[int] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        pedido = int(etree.fromstring(corpo).findtext(f".//{{{NS}}}ultNSU") or "0")
        self.pedidos.append(pedido)
        await asyncio.sleep(0.05)
        maximo = max(self.base)
        nsus = sorted(nsu for nsu in self.base if nsu > pedido)[: self.por_lote]
        if not nsus:
            return ret_dist("137", ult=pedido, maximo=maximo, motivo="Nenhum documento localizado")
        docs = tuple((nsu, self.base[nsu]) for nsu in nsus)
        return ret_dist("138", ult=nsus[-1], maximo=maximo, docs=docs)


class TestConcorrencia:
    async def test_duas_sincronizacoes_simultaneas_em_dois_contextos_nao_duplicam_nem_regridem(
        self, banco_limpo, tenant_id
    ) -> None:
        from app.db.session import obter_sessionmaker

        base = {numero: res_nfe(chave(numero)) for numero in range(1, 5)}
        autorizador = _AutorizadorFalso(base, por_lote=2)
        fabrica = obter_sessionmaker()

        async def uma() -> servico.ResumoSincronizacao:
            async with fabrica() as sessao:
                return await _sincronizar(sessao, _escopo(tenant_id), autorizador)

        primeiro, segundo = await asyncio.gather(uma(), uma())

        # Serializadas pela trava: a segunda pediu a partir do que a primeira gravou, nunca do zero de novo.
        assert autorizador.pedidos == [0, 2]
        assert sorted([primeiro.ultimo_nsu, segundo.ultimo_nsu]) == _n(2, 4)
        async with fabrica() as sessao:
            assert await _nsus(sessao, tenant_id) == _n(1, 2, 3, 4)
            linhas = await _recebidos(sessao, tenant_id)
            assert len(linhas) == len({linha.chave for linha in linhas}) == 4
            controle = await servico.ler_controle(sessao, _escopo(tenant_id))
            assert controle is not None and controle.ultimo_nsu == f"{4:015d}"

    async def test_resposta_zerada_na_segunda_nao_regride_o_nsu(
        self, banco_limpo, tenant_id
    ) -> None:
        """A segunda recebe o 137 com `ultNSU` zerado (Exemplo 2 da NT): o NSU da primeira fica."""
        from app.db.session import obter_sessionmaker

        lote = ret_dist(
            "138", ult=2, maximo=2, docs=((1, res_nfe(chave(1))), (2, res_nfe(chave(2))))
        )
        zerado = ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado")

        class _Atrasado:
            def __init__(self) -> None:
                self.pedidos: list[int] = []

            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                pedido = int(etree.fromstring(corpo).findtext(f".//{{{NS}}}ultNSU") or "0")
                self.pedidos.append(pedido)
                await asyncio.sleep(0.05)
                return lote if pedido == 0 else zerado

        fabrica = obter_sessionmaker()
        transporte = _Atrasado()

        async def uma() -> servico.ResumoSincronizacao | servico.EmEspera:
            async with fabrica() as sessao:
                try:
                    return await _sincronizar(sessao, _escopo(tenant_id), transporte)
                except servico.EmEspera as exc:
                    return exc

        resultados = await asyncio.gather(uma(), uma())
        # O primeiro lote fecha com ultNSU == maxNSU: a segunda encontra a espera gravada e nem sai.
        assert transporte.pedidos == [0]
        assert sum(isinstance(item, servico.EmEspera) for item in resultados) == 1
        async with fabrica() as sessao:
            assert await _nsus(sessao, tenant_id) == _n(1, 2)
            assert (
                await sessao.scalar(
                    select(func.count())
                    .select_from(DocumentoRecebido)
                    .where(DocumentoRecebido.tenant_id == tenant_id)
                )
                == 2
            )
            controle = await servico.ler_controle(sessao, _escopo(tenant_id))
            assert controle is not None and controle.ultimo_nsu == f"{2:015d}"


class TestEscopo:
    async def test_tenant_interessado_e_ambiente_nao_se_misturam(
        self, sessao_db, tenant_id
    ) -> None:
        outro = Tenant(
            slug="receb-outro", nome="Outro", api_key_prefix="rcb", api_key_hash="hash-rcb"
        )
        sessao_db.add(outro)
        await sessao_db.commit()
        outro_id = outro.id
        lote = ret_dist("138", ult=1, maximo=1, docs=((1, res_nfe(chave(1))),))
        escopos = (
            _escopo(tenant_id),
            _escopo(tenant_id, cnpj="11222333000262"),
            _escopo(tenant_id, ambiente="1"),
            _escopo(outro_id),
        )
        for escopo in escopos:
            # O outro tenant divide as esperas do mesmo CNPJ: consulta depois delas.
            quando = AGORA + ESPERA if escopo.tenant_id == outro_id else AGORA
            resumo = await _sincronizar(sessao_db, escopo, _Duble(lote), agora=quando)
            assert (resumo.gravados, resumo.documentos_novos) == (1, 1), escopo

        controles = await sessao_db.scalar(
            select(func.count())
            .select_from(DistribuicaoDfeControle)
            .where(DistribuicaoDfeControle.documento == "nfe")
        )
        assert controles == 4
        assert len(await _recebidos(sessao_db, tenant_id)) == 3
        assert len(await _recebidos(sessao_db, outro_id)) == 1
