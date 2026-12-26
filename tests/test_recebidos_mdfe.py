"""Distribuição DF-e do MDF-e no `/v2` (`app.recebidos.distribuicao` com o motor do MDF-e), com PostgreSQL real.

O que se prova, contra respostas sintéticas validadas no XSD oficial (`tests/recebidos_mdfe_comum.py`), com as
regras conferidas na NT MDF-e 2015.002 v1.03 (não copiadas da NF-e):

- **NSU contínuo**: o `distNSU` sai do `ultimo_nsu` gravado e o controle só anda para frente;
- **espera persistida** (§3.5): 137 e `ultNSU == maxNSU` gravam uma hora; o 678 (§3.11, sem prazo na NT: piso
  operacional de uma hora) barra os dois modos e não adota o `ultNSU` dele; a chamada na espera é recusada **sem
  tocar o transporte**, e o `consNSU` de lacuna só passa na espera de "sem documentos";
- **sem duplicata** por NSU e por chave; **sem lacuna** silenciosa: NSU que falta, `docZip` ilegível ou fora do
  XSD vira lacuna (o `/v1` recusaria o lote inteiro e travaria a distribuição), e o `consNSU` a fecha;
- **retomada após falha no meio do lote** e **concorrência** em dois contextos de banco;
- **escopo**: tenant, interessado e ambiente não se misturam;
- **migração do `/v1`**: o `/v1` e o `/v2` dividem o mesmo controle de NSU (um continua de onde o outro parou) e o
  documento válido que o `/v1` busca entra na mesma visão por chave.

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
from app.mdfe import dfe_servico
from app.nfe.transporte import ClienteSefaz
from app.recebidos import distribuicao as servico
from app.recebidos.distribuicao_mdfe import MOTOR
from app.recebidos.repositorio import Escopo
from lxml import etree
from sqlalchemy import func, select

from tests.recebidos_comum import CNPJ_INTERESSADO, zipado
from tests.recebidos_mdfe_comum import (
    NS,
    URL_DIST_HOMOLOGACAO,
    chave,
    mdfe_proc,
    proc_evento,
    ret_dist,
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

    def nsu_pedido(self, indice: int = -1) -> tuple[str, str | None]:
        raiz = etree.fromstring(self.pedidos[indice])
        dist = raiz.findtext(f".//{{{NS}}}ultNSU")
        return (
            ("distNSU", dist) if dist is not None else ("consNSU", raiz.findtext(f".//{{{NS}}}NSU"))
        )


def _escopo(tenant_id: uuid.UUID, *, cnpj: str = CNPJ_INTERESSADO, ambiente: str = "2") -> Escopo:
    return Escopo(tenant_id=tenant_id, cnpj=cnpj, ambiente=ambiente, modelo="mdfe")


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


def _mdfe(numero: int) -> bytes:
    return mdfe_proc(numero)[1]


class TestNsuContinuo:
    async def test_primeiro_lote_do_zero_e_o_seguinte_do_ultnsu_com_cancelamento(
        self, sessao_db, tenant_id
    ) -> None:
        c1, c2 = chave(1), chave(2)
        duble = _Duble(
            ret_dist("138", ult=2, maximo=5, docs=((1, _mdfe(1)), (2, _mdfe(2)))),
            ret_dist("138", ult=3, maximo=5, docs=((3, proc_evento(c1)),)),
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
        assert (segundo.ultimo_nsu, segundo.documentos_atualizados) == (f"{3:015d}", 1)
        linhas = await _recebidos(sessao_db, tenant_id)
        assert [(linha.modelo, linha.chave, linha.situacao, linha.nsu) for linha in linhas] == [
            ("mdfe", c1, "cancelada", f"{3:015d}"),
            ("mdfe", c2, "autorizada", f"{2:015d}"),
        ]
        assert all(linha.tipo == "completo" and linha.xml_completo for linha in linhas)

    async def test_ultnsu_menor_que_o_pedido_nao_faz_o_controle_voltar(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(
            ret_dist("138", ult=2, maximo=9, docs=((2, _mdfe(2)),)),
            ret_dist("137", ult=0, maximo=9, motivo="Nenhum documento localizado"),
        )
        await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert (resumo.ultimo_nsu, resumo.max_nsu) == (f"{2:015d}", f"{9:015d}")

    async def test_rejeicao_nao_mexe_no_nsu(self, sessao_db, tenant_id) -> None:
        duble = _Duble(
            ret_dist("138", ult=2, maximo=9, docs=((2, _mdfe(2)),)),
            ret_dist("730", ult=0, maximo=0, motivo="Rejeicao: NSU solicitado muito antigo"),
        )
        await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert (resumo.cstat, resumo.ultimo_nsu, resumo.gravados) == ("730", f"{2:015d}", 0)
        controle = await servico.ler_controle(sessao_db, _escopo(tenant_id))
        assert controle is not None and controle.ultimo_cstat == "730"
        assert controle.proxima_consulta_em is None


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

    async def test_137_com_ultnsu_atras_do_maxnsu_tambem_espera(self, sessao_db, tenant_id) -> None:
        """NT §3.5: o 137 do `distNSU` já é a indicação de que não há documento; não depende do `maxNSU`."""
        duble = _Duble(ret_dist("137", ult=0, maximo=4, motivo="Nenhum documento localizado"))
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert (resumo.proxima_consulta_em, resumo.motivo_espera) == (
            AGORA + ESPERA,
            servico.SEM_DOCUMENTOS,
        )

    async def test_ultnsu_igual_ao_maxnsu_com_documento_tambem_espera(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(ret_dist("138", ult=1, maximo=1, docs=((1, _mdfe(1)),)))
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
            ret_dist("138", ult=1, maximo=3, docs=((1, _mdfe(1)),)),
        )
        await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble, agora=AGORA + ESPERA)
        assert resumo.proxima_consulta_em is None and resumo.motivo_espera is None
        assert resumo.deve_continuar

    async def test_678_barra_todos_os_modos_e_nao_adota_o_ultnsu_dele(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(
            ret_dist("138", ult=1, maximo=9, docs=((1, _mdfe(1)),)),
            ret_dist("678", ult=7, maximo=9, motivo="Rejeicao: Consumo indevido"),
        )
        await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert (resumo.cstat, resumo.ultimo_nsu) == ("678", f"{1:015d}")
        assert resumo.motivo_espera == servico.CONSUMO_INDEVIDO
        assert resumo.proxima_consulta_em == AGORA + ESPERA

        for nsu in (None, "5"):
            with pytest.raises(servico.EmEspera, match="consumo_indevido"):
                await _sincronizar(sessao_db, _escopo(tenant_id), duble, nsu=nsu)
        assert len(duble.pedidos) == 2

    async def test_656_da_nfe_nao_e_consumo_indevido_no_mdfe(self, sessao_db, tenant_id) -> None:
        """O código do consumo indevido é do motor: no MDF-e o 656 é só uma rejeição, sem espera."""
        duble = _Duble(ret_dist("656", ult=0, maximo=0, motivo="Rejeicao qualquer"))
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert resumo.motivo_espera is None and resumo.proxima_consulta_em is None

    async def test_consnsu_de_lacuna_passa_na_espera_de_sem_documentos(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(
            ret_dist("138", ult=3, maximo=3, docs=((1, _mdfe(1)), (3, _mdfe(3)))),
            ret_dist("138", ult=3, maximo=3, docs=((2, _mdfe(2)),)),
        )
        primeiro = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert primeiro.lacunas == tuple(_n(2)) and primeiro.motivo_espera == servico.SEM_DOCUMENTOS

        fechada = await _sincronizar(sessao_db, _escopo(tenant_id), duble, nsu="2")
        assert duble.nsu_pedido() == ("consNSU", f"{2:015d}")
        assert (fechada.modo, fechada.lacunas, fechada.gravados) == ("consNSU", (), 1)
        assert fechada.proxima_consulta_em == AGORA + ESPERA, "o consNSU não desfaz a espera"


class TestSemDuplicataSemLacuna:
    async def test_repetir_o_mesmo_lote_nao_duplica(self, sessao_db, tenant_id) -> None:
        lote = ret_dist("138", ult=2, maximo=5, docs=((1, _mdfe(1)), (2, _mdfe(2))))
        await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(lote))
        controle = await servico.ler_controle(sessao_db, _escopo(tenant_id))
        assert controle is not None
        controle.ultimo_nsu = "0" * 15
        await sessao_db.commit()

        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(lote))
        assert (resumo.gravados, resumo.repetidos, resumo.documentos_novos) == (0, 2, 0)
        assert await _nsus(sessao_db, tenant_id) == _n(1, 2)
        assert len(await _recebidos(sessao_db, tenant_id)) == 2

    async def test_mesma_chave_em_outro_nsu_atualiza_a_mesma_linha(
        self, sessao_db, tenant_id
    ) -> None:
        lote = ret_dist("138", ult=2, maximo=5, docs=((1, _mdfe(1)), (2, _mdfe(1))))
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(lote))
        assert (resumo.gravados, resumo.documentos_novos, resumo.documentos_atualizados) == (
            2,
            1,
            1,
        )
        linhas = await _recebidos(sessao_db, tenant_id)
        assert len(linhas) == 1 and linhas[0].nsu == f"{2:015d}"

    async def test_docozip_ilegivel_ou_fora_do_xsd_vira_lacuna_e_nao_trava(
        self, sessao_db, tenant_id
    ) -> None:
        lote = ret_dist(
            "138",
            ult=4,
            maximo=9,
            docs=((1, _mdfe(1)),),
            brutos=(
                (2, "procMDFe_v3.00.xsd", "bmFvIGUgZ3ppcA=="),  # base64 de "nao e gzip"
                (
                    3,
                    "procMDFe_v3.00.xsd",
                    zipado(f'<mdfeProc xmlns="{NS}" versao="3.00"/>'.encode()),
                ),
                (4, "procEventoMDFe_v3.00.xsd", zipado(b"<outro/>")),
            ),
        )
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(lote))

        # O ilegível (2) nem chega ao leitor e os outros dois o leitor recusa no XSD.
        assert resumo.recusados == tuple(_n(2, 3, 4))
        assert resumo.lacunas == tuple(_n(2, 3, 4))
        assert (resumo.gravados, resumo.ultimo_nsu, resumo.deve_continuar) == (
            1,
            f"{4:015d}",
            True,
        ), "o resto do lote anda: a distribuição não fica presa no NSU ruim"
        assert await _nsus(sessao_db, tenant_id) == _n(1)

    async def test_consnsu_com_137_fecha_a_lacuna_e_com_documento_invalido_nao(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(
            ret_dist("138", ult=3, maximo=9, docs=((1, _mdfe(1)), (3, _mdfe(3)))),
            ret_dist(
                "138",
                ult=3,
                maximo=9,
                brutos=((2, "procMDFe_v3.00.xsd", zipado(b"<invalido/>")),),
            ),
            ret_dist("137", ult=3, maximo=9, motivo="Nenhum documento localizado"),
        )
        await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        invalido = await _sincronizar(sessao_db, _escopo(tenant_id), duble, nsu="2")
        assert invalido.lacunas == tuple(_n(2)), "documento fora do XSD não fecha a lacuna"
        fechada = await _sincronizar(sessao_db, _escopo(tenant_id), duble, nsu="2")
        assert fechada.lacunas == ()

    async def test_evento_de_chave_sem_linha_fica_so_na_distribuicao(
        self, sessao_db, tenant_id
    ) -> None:
        lote = ret_dist(
            "138",
            ult=2,
            maximo=5,
            docs=((1, proc_evento(chave(7))), (2, proc_evento(chave(8), tipo="110112"))),
        )
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(lote))
        assert (resumo.gravados, resumo.documentos_novos, resumo.documentos_atualizados) == (
            2,
            0,
            0,
        )
        assert await _recebidos(sessao_db, tenant_id) == []


class TestLoteRecusado:
    @pytest.mark.parametrize(
        ("retorno", "mensagem"),
        [
            (ret_dist("138", ult=3, maximo=3, docs=((2, _mdfe(2)), (1, _mdfe(1)))), "ordem"),
            (ret_dist("138", ult=3, maximo=9, docs=((5, _mdfe(5)),)), "fora de"),
            (
                ret_dist("137", ult=60, maximo=60, motivo="Nenhum documento localizado"),
                "cabe num lote",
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
        duble = _Duble(ret_dist("138", ult=0, maximo=0, docs=((8, _mdfe(8)),)))
        with pytest.raises(servico.LoteIncoerente, match="consNSU"):
            await _sincronizar(sessao_db, _escopo(tenant_id), duble, nsu="7")

    async def test_retorno_fora_do_xsd_nao_grava_nada(self, sessao_db, tenant_id) -> None:
        resposta = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            + f'<retDistDFeInt xmlns="{NS}" versao="1.00"><cStat>138</cStat></retDistDFeInt>'.encode()
            + b"</soap:Body></soap:Envelope>"
        )
        with pytest.raises(servico.RetornoForaDoLeiaute, match=r"retDistDFeInt_v1\.00"):
            await _sincronizar(sessao_db, _escopo(tenant_id), _Duble(resposta))
        await sessao_db.rollback()
        assert await servico.ler_controle(sessao_db, _escopo(tenant_id)) is None


class TestRetomada:
    async def test_falha_no_meio_do_lote_nao_deixa_nada_e_o_mesmo_pedido_grava_tudo(
        self, sessao_db, tenant_id, monkeypatch
    ) -> None:
        lote = ret_dist(
            "138", ult=4, maximo=8, docs=tuple((numero, _mdfe(numero)) for numero in (1, 2, 3, 4))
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

        assert inseridos == _n(1, 2, 3)
        assert await _nsus(sessao_db, tenant_id) == []
        assert await _recebidos(sessao_db, tenant_id) == []
        assert await servico.ler_controle(sessao_db, _escopo(tenant_id)) is None

        duble = _Duble(lote)
        resumo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert duble.nsu_pedido() == ("distNSU", "0" * 15), "a retomada pede o mesmo lote"
        assert (resumo.gravados, resumo.ultimo_nsu) == (4, f"{4:015d}")
        assert await _nsus(sessao_db, tenant_id) == _n(1, 2, 3, 4)


class _AutorizadorFalso:
    """AN do MDF-e de mentira: serve os NSUs de `base` a partir do `ultNSU` pedido, `por_lote` de cada vez."""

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
        docs = tuple((nsu, self.base[nsu]) for nsu in nsus)
        return ret_dist("138", ult=nsus[-1], maximo=maximo, docs=docs)


class TestConcorrencia:
    async def test_duas_sincronizacoes_simultaneas_em_dois_contextos_nao_duplicam_nem_regridem(
        self, banco_limpo, tenant_id
    ) -> None:
        from app.db.session import obter_sessionmaker

        base = {numero: _mdfe(numero) for numero in range(1, 5)}
        autorizador = _AutorizadorFalso(base, por_lote=2)
        fabrica = obter_sessionmaker()

        async def uma() -> servico.ResumoSincronizacao:
            async with fabrica() as sessao:
                return await _sincronizar(sessao, _escopo(tenant_id), autorizador)

        primeiro, segundo = await asyncio.gather(uma(), uma())

        assert autorizador.pedidos == [0, 2]
        assert sorted([primeiro.ultimo_nsu, segundo.ultimo_nsu]) == _n(2, 4)
        async with fabrica() as sessao:
            assert await _nsus(sessao, tenant_id) == _n(1, 2, 3, 4)
            linhas = await _recebidos(sessao, tenant_id)
            assert len(linhas) == len({linha.chave for linha in linhas}) == 4


class TestEscopo:
    async def test_tenant_interessado_e_ambiente_nao_se_misturam(
        self, sessao_db, tenant_id
    ) -> None:
        outro = Tenant(
            slug="receb-mdfe-outro", nome="Outro", api_key_prefix="rcm", api_key_hash="hash-rcm"
        )
        sessao_db.add(outro)
        await sessao_db.commit()
        outro_id = outro.id
        lote = ret_dist("138", ult=1, maximo=1, docs=((1, _mdfe(1)),))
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
            .where(DistribuicaoDfeControle.documento == "mdfe")
        )
        assert controles == 4
        assert len(await _recebidos(sessao_db, tenant_id)) == 3
        assert len(await _recebidos(sessao_db, outro_id)) == 1


class TestMigracaoDoV1:
    async def _v1(self, sessao, tenant_id, duble, *, nsu=None):
        resumo = await dfe_servico.consultar(
            sessao,
            tenant_id=tenant_id,
            cnpj=CNPJ_INTERESSADO,
            ambiente="2",
            url=URL_DIST_HOMOLOGACAO,
            cliente=ClienteSefaz(duble),
            agora=AGORA,
            nsu=nsu,
        )
        await sessao.commit()
        return resumo

    async def test_v1_e_v2_dividem_o_controle_e_a_visao_por_chave(
        self, sessao_db, tenant_id
    ) -> None:
        c1 = chave(1)
        duble = _Duble(
            ret_dist("138", ult=2, maximo=9, docs=((1, _mdfe(1)), (2, proc_evento(c1)))),
            ret_dist("138", ult=4, maximo=9, docs=((3, _mdfe(3)), (4, _mdfe(4)))),
        )
        primeiro = await self._v1(sessao_db, tenant_id, duble)
        assert (primeiro.gravados, primeiro.ultimo_nsu) == (2, f"{2:015d}")
        linhas = await _recebidos(sessao_db, tenant_id)
        assert [(linha.chave, linha.situacao) for linha in linhas] == [(c1, "cancelada")], (
            "o documento válido do /v1 entra na visão do /v2, já com o cancelamento"
        )

        segundo = await _sincronizar(sessao_db, _escopo(tenant_id), duble)
        assert duble.nsu_pedido() == ("distNSU", f"{2:015d}"), "o /v2 continua de onde o /v1 parou"
        assert (segundo.gravados, segundo.documentos_novos) == (2, 2)
        assert len(await _recebidos(sessao_db, tenant_id)) == 3

    async def test_v1_continua_gravando_o_que_nao_valida_mas_fora_da_visao(
        self, sessao_db, tenant_id
    ) -> None:
        lote = ret_dist(
            "138",
            ult=2,
            maximo=2,
            docs=((1, _mdfe(1)),),
            brutos=((2, "procEventoMDFe_v3.00.xsd", zipado(b"<eventoQualquer/>")),),
        )
        resumo = await self._v1(sessao_db, tenant_id, _Duble(lote))
        assert (resumo.gravados, resumo.lacunas) == (2, ()), "o /v1 não mudou de comportamento"
        assert await _nsus(sessao_db, tenant_id) == _n(1, 2)
        assert [linha.chave for linha in await _recebidos(sessao_db, tenant_id)] == [chave(1)]
