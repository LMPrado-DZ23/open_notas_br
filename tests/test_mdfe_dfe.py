"""Distribuição DF-e do MDF-e (`MDFeDistribuicaoDFe`, NT MDF-e 2015.002 v1.03): leiaute, controle de NSU e rotas.

O que se prova:

- pedido (`distNSU`/`consNSU`) e retornos sintéticos (137, 138 com `docZip`, 678 e rejeição) **validados no XSD**
  oficial do pacote `PL_MDFeDistDFe_100`;
- **sem duplicata** (reprocessar o lote conta repetidos) e **sem lacuna** (NSU pulado vira pendência e é fechado
  por `consNSU`, com 138 ou 137);
- **retomada após falha no meio do lote**: nada fica gravado, o controle não anda, e o mesmo pedido grava tudo uma
  vez só;
- **espera persistida** (NT §3.5: uma hora quando `ultNSU == maxNSU`; §3.11: 678) que barra a consulta sem chamar o
  autorizador, e a lacuna continua pedível na espera de "sem documentos";
- **escopo**: tenant, CNPJ interessado e ambiente não se misturam.

Nada fala com a SEFAZ: o transporte é dublê.
"""

from __future__ import annotations

import base64
import gzip
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import transportes_mdfe_dfe as rota
from app.db.models.distribuicao_dfe import DistribuicaoDfeDocumento
from app.mdfe import dfe
from app.mdfe import dfe_servico as servico
from app.nfe.transporte import ClienteSefaz, ErroTransporte
from lxml import etree
from sqlalchemy import func, select, text

from tests.mdfe_consultas_comum import NS_MDFE, autorizador_falso, catalogo_mdfe, envelope
from tests.nfe_comum import tenant_com_escopo
from tests.test_fase2_certificado import CNPJ, SENHA, gerar_pfx

__all__ = ["autorizador_falso", "catalogo_mdfe"]

CHAVE = "52261211222333000181580010000000011234567890"
AGORA = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)
URL = "https://mdfe-homologacao.svrs.rs.gov.br/ws/MDFeDistribuicaoDFe/MDFeDistribuicaoDFe.asmx"


def proc_evento(nsu: int) -> bytes:
    return (
        f'<procEventoMDFe xmlns="{NS_MDFE}" versao="3.00"><eventoMDFe versao="3.00">'
        f"<infEvento><chMDFe>{CHAVE}</chMDFe><nSeqEvento>{nsu}</nSeqEvento></infEvento>"
        "</eventoMDFe></procEventoMDFe>"
    ).encode()


def zipado(xml: bytes) -> str:
    return base64.b64encode(gzip.compress(xml, mtime=0)).decode("ascii")


def ret_dist(
    cstat: str,
    *,
    ult: int,
    maximo: int,
    nsus: tuple[int, ...] = (),
    motivo: str = "Documento localizado",
    conteudo: dict[int, str] | None = None,
) -> str:
    docs = "".join(
        f'<docZip NSU="{nsu:015d}" schema="procEventoMDFe_v3.00.xsd">'
        f"{(conteudo or {}).get(nsu, zipado(proc_evento(nsu)))}</docZip>"
        for nsu in nsus
    )
    lote = f"<loteDistDFeInt>{docs}</loteDistDFeInt>" if nsus else ""
    return (
        f'<retDistDFeInt xmlns="{NS_MDFE}" versao="1.00"><tpAmb>2</tpAmb><verAplic>RS20261201</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo><dhResp>2026-12-10T12:00:00</dhResp>"
        f"<ultNSU>{ult:015d}</ultNSU><maxNSU>{maximo:015d}</maxNSU>{lote}</retDistDFeInt>"
    )


#: Uma hora contada da resposta, mais a folga de 2 minutos.
ESPERA = timedelta(hours=1, minutes=2)


class TestLeiaute:
    def test_dist_nsu_valido_no_xsd(self) -> None:
        xml = dfe.montar_dist_nsu(cnpj=CNPJ, ult_nsu="0", ambiente="1")
        raiz = etree.fromstring(xml)
        assert raiz.tag == f"{{{NS_MDFE}}}distDFeInt" and raiz.get("versao") == "1.00"
        assert raiz.findtext(f"{{{NS_MDFE}}}distNSU/{{{NS_MDFE}}}ultNSU") == "0" * 15
        # O leiaute do MDF-e não tem `cUFAutor` nem consulta por chave (os da NF-e têm).
        assert raiz.find(f"{{{NS_MDFE}}}cUFAutor") is None

    def test_cons_nsu_valido_no_xsd(self) -> None:
        xml = dfe.montar_cons_nsu(
            cnpj=CNPJ,
            nsu="42",
            ambiente="2",
        )
        assert etree.fromstring(xml).findtext(f".//{{{NS_MDFE}}}NSU") == "000000000000042"
        dfe.validar(xml, arquivo=dfe.SCHEMA_PEDIDO)

    @pytest.mark.parametrize(
        ("kwargs", "mensagem"),
        [
            ({"cnpj": CNPJ, "ult_nsu": "0", "ambiente": "3"}, "ambiente"),
            ({"cnpj": CNPJ, "ult_nsu": "x", "ambiente": "2"}, "ultNSU"),
            ({"cnpj": CNPJ, "ult_nsu": "1" * 16, "ambiente": "2"}, "ultNSU"),
            ({"cnpj": "123", "ult_nsu": "0", "ambiente": "2"}, "distDFeInt"),
        ],
    )
    def test_pedido_fora_do_leiaute(self, kwargs, mensagem) -> None:
        with pytest.raises(dfe.ErroDistribuicao, match=mensagem):
            dfe.montar_dist_nsu(**kwargs)

    @pytest.mark.parametrize(
        "retorno",
        [
            ret_dist("138", ult=3, maximo=9, nsus=(1, 2, 3)),
            ret_dist("137", ult=9, maximo=9, motivo="Nenhum documento localizado"),
            ret_dist("678", ult=0, maximo=0, motivo="Rejeicao: Consumo indevido"),
            ret_dist("491", ult=0, maximo=0, motivo="Rejeicao: CNPJ-Base difere"),
        ],
    )
    def test_retornos_sinteticos_validos_no_xsd(self, retorno) -> None:
        dfe.validar(retorno.encode(), arquivo=dfe.SCHEMA_RETORNO)

    def test_retorno_fora_do_xsd_e_detectado(self) -> None:
        with pytest.raises(dfe.ErroDistribuicao, match="retDistDFeInt"):
            dfe.validar(
                b'<retDistDFeInt xmlns="http://www.portalfiscal.inf.br/mdfe"/>',
                arquivo=dfe.SCHEMA_RETORNO,
            )

    def test_interpreta_e_descompacta(self) -> None:
        resultado = dfe.interpretar_retorno(envelope(ret_dist("138", ult=3, maximo=9, nsus=(2, 3))))
        assert resultado.cstat == "138" and resultado.ambiente == "2"
        assert (resultado.ultimo_nsu, resultado.max_nsu) == ("000000000000003", "000000000000009")
        assert [d.nsu for d in resultado.documentos] == ["000000000000002", "000000000000003"]
        assert resultado.documentos[0].schema == "procEventoMDFe_v3.00.xsd"
        assert resultado.documentos[0].xml == proc_evento(2)

    @pytest.mark.parametrize(
        ("bruto", "mensagem"),
        [
            (b'<!DOCTYPE x [<!ENTITY a "b">]><x/>', "DOCTYPE"),
            (b"<nao fecha", "mal formada"),
            (b'<retDistDFeInt xmlns="http://www.portalfiscal.inf.br/nfe"/>', "não é"),
            (
                f'<retDistDFeInt xmlns="{NS_MDFE}"><ultNSU>1</ultNSU></retDistDFeInt>'.encode(),
                "sem cStat",
            ),
            (
                ret_dist("138", ult=1, maximo=1, nsus=(1,), conteudo={1: "nao-e-base64!"}).encode(),
                "ilegível",
            ),
            (
                ret_dist("138", ult=60, maximo=60, nsus=tuple(range(1, 52))).encode(),
                "acima do máximo",
            ),
            (
                ret_dist("138", ult=1, maximo=1, nsus=(1,))
                .replace('NSU="000000000000001"', 'NSU=""')
                .encode(),
                "NSU do docZip",
            ),
        ],
    )
    def test_resposta_ilegivel_recusa_o_lote(self, bruto, mensagem) -> None:
        with pytest.raises(dfe.ErroDistribuicao, match=mensagem):
            dfe.interpretar_retorno(bruto)

    def test_chave_do_documento_recebido(self) -> None:
        assert dfe.chave_do_xml(proc_evento(1)) == CHAVE
        proc_mdfe = (
            f'<mdfeProc xmlns="{NS_MDFE}"><MDFe><infMDFe Id="MDFe{CHAVE}"/></MDFe></mdfeProc>'
        )
        assert dfe.chave_do_xml(proc_mdfe.encode()) == CHAVE
        assert dfe.chave_do_xml(f'<x xmlns="{NS_MDFE}"><infMDFe/></x>'.encode()) is None
        assert dfe.chave_do_xml(b"<x/>") is None
        assert dfe.chave_do_xml(b"<quebrado") is None


class _Duble:
    """Transporte que devolve as respostas em fila e guarda os pedidos."""

    def __init__(self, *respostas: str) -> None:
        self.respostas = list(respostas)
        self.pedidos: list[bytes] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.pedidos.append(corpo)
        return envelope(self.respostas.pop(0))

    def ultimo_pedido(self) -> etree._Element:
        corpo = etree.fromstring(self.pedidos[-1])
        return corpo.find(f".//{{{NS_MDFE}}}distDFeInt")


async def _consultar(
    sessao_db, tenant_id, duble, *, nsu=None, agora=AGORA, cnpj=CNPJ, ambiente="2"
):
    return await servico.consultar(
        sessao_db,
        tenant_id=tenant_id,
        cnpj=cnpj,
        ambiente=ambiente,
        url=URL,
        cliente=ClienteSefaz(duble),
        agora=agora,
        nsu=nsu,
    )


async def _documentos(sessao_db, tenant_id) -> list[str]:
    sessao_db.expire_all()
    return list(
        (
            await sessao_db.execute(
                select(DistribuicaoDfeDocumento.nsu)
                .where(DistribuicaoDfeDocumento.tenant_id == tenant_id)
                .order_by(DistribuicaoDfeDocumento.nsu)
            )
        )
        .scalars()
        .all()
    )


def _n(*numeros: int) -> list[str]:
    return [f"{numero:015d}" for numero in numeros]


class TestControleDeNSU:
    async def test_primeira_consulta_comeca_no_primeiro_nsu_entregue(
        self, sessao_db, tenant_id
    ) -> None:
        """ultNSU zero: o autorizador entrega os últimos 6 meses (NT §3.1); NSU anterior não é lacuna."""
        duble = _Duble(ret_dist("138", ult=1003, maximo=1010, nsus=(1001, 1003)))
        resumo = await _consultar(sessao_db, tenant_id, duble)
        await sessao_db.commit()

        assert duble.ultimo_pedido().findtext(f".//{{{NS_MDFE}}}ultNSU") == "0" * 15
        assert (resumo.gravados, resumo.repetidos) == (2, 0)
        assert resumo.lacunas == tuple(_n(1002))
        assert resumo.ultimo_nsu == f"{1003:015d}" and resumo.max_nsu == f"{1010:015d}"
        assert resumo.deve_continuar is True and resumo.proxima_consulta_em is None
        assert await _documentos(sessao_db, tenant_id) == _n(1001, 1003)
        documento = await sessao_db.scalar(select(DistribuicaoDfeDocumento).limit(1))
        assert documento.chave == CHAVE and documento.schema == "procEventoMDFe_v3.00.xsd"

    async def test_continua_do_controle_e_fecha_lacuna_por_cons_nsu(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(
            ret_dist("138", ult=5, maximo=9, nsus=(1, 2, 3, 4, 5)),
            ret_dist("138", ult=9, maximo=12, nsus=(6, 8, 9)),
            ret_dist("138", ult=12, maximo=12, nsus=(7,)),
            ret_dist("137", ult=12, maximo=12, motivo="Nenhum documento localizado"),
        )
        await _consultar(sessao_db, tenant_id, duble)
        segunda = await _consultar(sessao_db, tenant_id, duble)
        assert duble.ultimo_pedido().findtext(f".//{{{NS_MDFE}}}ultNSU") == f"{5:015d}"
        assert segunda.lacunas == tuple(_n(7))
        assert segunda.ultimo_nsu == f"{9:015d}"

        lacuna = await _consultar(sessao_db, tenant_id, duble, nsu="7")
        assert (
            duble.ultimo_pedido().findtext(f".//{{{NS_MDFE}}}consNSU/{{{NS_MDFE}}}NSU")
            == f"{7:015d}"
        )
        assert lacuna.lacunas == () and lacuna.gravados == 1
        # consNSU não mexe no ultNSU do controle: ele é da distribuição.
        assert lacuna.ultimo_nsu == f"{9:015d}"
        await sessao_db.commit()
        assert await _documentos(sessao_db, tenant_id) == _n(1, 2, 3, 4, 5, 6, 7, 8, 9)

    async def test_137_em_cons_nsu_fecha_a_lacuna_sem_documento(self, sessao_db, tenant_id) -> None:
        """NT §3.6: 137 no consNSU = o NSU não foi gerado e deve ser desconsiderado."""
        duble = _Duble(
            ret_dist("138", ult=3, maximo=5, nsus=(1, 3)),
            ret_dist("137", ult=5, maximo=5, motivo="Nenhum documento localizado"),
        )
        assert (await _consultar(sessao_db, tenant_id, duble)).lacunas == tuple(_n(2))
        resumo = await _consultar(sessao_db, tenant_id, duble, nsu="2")
        assert resumo.lacunas == () and resumo.gravados == 0

    async def test_reprocessar_o_mesmo_lote_nao_duplica(self, sessao_db, tenant_id) -> None:
        duble = _Duble(
            ret_dist("138", ult=3, maximo=6, nsus=(1, 2, 3)),
            # O mesmo NSU pedido de novo por consNSU: já existe, conta como repetido.
            ret_dist("138", ult=6, maximo=6, nsus=(2,)),
        )
        await _consultar(sessao_db, tenant_id, duble)
        await sessao_db.commit()
        repetido = await _consultar(sessao_db, tenant_id, duble, nsu="2")
        await sessao_db.commit()
        assert (repetido.gravados, repetido.repetidos) == (0, 1)
        total = await sessao_db.scalar(select(func.count()).select_from(DistribuicaoDfeDocumento))
        assert total == 3
        assert await _documentos(sessao_db, tenant_id) == _n(1, 2, 3)

    async def test_rejeicao_nao_mexe_no_nsu(self, sessao_db, tenant_id) -> None:
        duble = _Duble(
            ret_dist("138", ult=2, maximo=4, nsus=(1, 2)),
            ret_dist("491", ult=0, maximo=0, motivo="Rejeicao: CNPJ-Base difere"),
        )
        await _consultar(sessao_db, tenant_id, duble)
        rejeitada = await _consultar(sessao_db, tenant_id, duble)
        assert rejeitada.cstat == "491"
        assert (rejeitada.ultimo_nsu, rejeitada.max_nsu) == (f"{2:015d}", f"{4:015d}")
        assert rejeitada.proxima_consulta_em is None
        controle = await servico.ler_controle(
            sessao_db, tenant_id=tenant_id, cnpj=CNPJ, ambiente="2"
        )
        assert controle.ultimo_cstat == "491"


class TestEspera:
    async def test_sem_mais_documentos_espera_uma_hora_e_lacuna_segue_livre(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(
            ret_dist("138", ult=3, maximo=3, nsus=(1, 3)),
            ret_dist("138", ult=3, maximo=3, nsus=(2,)),
            ret_dist("137", ult=3, maximo=3, motivo="Nenhum documento localizado"),
        )
        resumo = await _consultar(sessao_db, tenant_id, duble)
        assert resumo.proxima_consulta_em == AGORA + ESPERA
        assert resumo.motivo_espera == servico.SEM_DOCUMENTOS
        assert resumo.deve_continuar is False

        with pytest.raises(servico.EmEspera) as espera:
            await _consultar(sessao_db, tenant_id, duble, agora=AGORA + timedelta(minutes=59))
        assert espera.value.ate == AGORA + ESPERA
        assert len(duble.pedidos) == 1, "na espera o autorizador não é chamado"

        lacuna = await _consultar(
            sessao_db, tenant_id, duble, nsu="2", agora=AGORA + timedelta(minutes=5)
        )
        assert lacuna.lacunas == ()

        depois = await _consultar(
            sessao_db, tenant_id, duble, agora=AGORA + ESPERA + timedelta(seconds=1)
        )
        assert depois.cstat == "137"
        assert depois.proxima_consulta_em == AGORA + 2 * ESPERA + timedelta(seconds=1)

    async def test_espera_vem_do_banco_entre_sessoes(self, sessao_db, tenant_id) -> None:
        await _consultar(sessao_db, tenant_id, _Duble(ret_dist("137", ult=0, maximo=0)))
        await sessao_db.commit()
        sessao_db.expire_all()
        controle = await servico.ler_controle(
            sessao_db, tenant_id=tenant_id, cnpj=CNPJ, ambiente="2"
        )
        assert controle.proxima_consulta_em == AGORA + ESPERA
        assert controle.motivo_espera == "sem_documentos"

    async def test_678_barra_inclusive_cons_nsu(self, sessao_db, tenant_id) -> None:
        duble = _Duble(ret_dist("678", ult=0, maximo=0, motivo="Rejeicao: Consumo indevido"))
        resumo = await _consultar(sessao_db, tenant_id, duble)
        assert resumo.motivo_espera == servico.CONSUMO_INDEVIDO
        assert resumo.proxima_consulta_em == AGORA + servico.ESPERA_CONSUMO_INDEVIDO + timedelta(
            minutes=2
        )
        with pytest.raises(servico.EmEspera) as espera:
            await _consultar(
                sessao_db, tenant_id, duble, nsu="1", agora=AGORA + timedelta(minutes=1)
            )
        assert espera.value.motivo == "consumo_indevido"
        assert len(duble.pedidos) == 1

    async def test_lote_com_mais_a_buscar_limpa_a_espera(self, sessao_db, tenant_id) -> None:
        duble = _Duble(
            ret_dist("137", ult=0, maximo=0),
            ret_dist("138", ult=1, maximo=5, nsus=(1,)),
        )
        await _consultar(sessao_db, tenant_id, duble)
        resumo = await _consultar(sessao_db, tenant_id, duble, agora=AGORA + timedelta(hours=2))
        assert resumo.proxima_consulta_em is None and resumo.motivo_espera is None


class TestSaltoDeNSU:
    """Um `ultNSU` absurdo não pode virar uma lista de lacunas do tamanho do salto (memória e laço)."""

    @pytest.mark.parametrize("pedido_inicial", [0, 5])
    async def test_salto_gigante_e_recusado_na_hora_sem_gravar(
        self, sessao_db, tenant_id, pedido_inicial
    ) -> None:
        import time

        if pedido_inicial:
            await _consultar(
                sessao_db, tenant_id, _Duble(ret_dist("138", ult=5, maximo=9, nsus=(1, 2, 3, 4, 5)))
            )
            await sessao_db.commit()
        antes = await _documentos(sessao_db, tenant_id)
        salto = ret_dist("138", ult=999999999999999, maximo=999999999999999, nsus=(6,))
        inicio = time.perf_counter()
        with pytest.raises(dfe.ErroDistribuicao, match="mais do que cabe"):
            await _consultar(sessao_db, tenant_id, _Duble(salto))
        assert time.perf_counter() - inicio < 2.0, (
            "a recusa tem de ser pela conta, não pela enumeração"
        )
        await sessao_db.rollback()
        assert await _documentos(sessao_db, tenant_id) == antes
        controle = await servico.ler_controle(
            sessao_db, tenant_id=tenant_id, cnpj=CNPJ, ambiente="2"
        )
        if pedido_inicial:
            assert controle.ultimo_nsu == f"{5:015d}"
        else:
            assert controle is None

    def test_limite_exato_ainda_passa(self) -> None:
        """50 lacunas cabem; 51 não (NT §3.5: 50 por lote)."""
        cabe = dfe.ResultadoDistMDFe(
            cstat="138",
            motivo=None,
            ambiente="2",
            ultimo_nsu=f"{51:015d}",
            max_nsu=f"{51:015d}",
            nsus=(),
        )
        assert len(servico._conferir_lote(cabe, pedido=1, por_nsu=None)) == 50
        passa = dfe.ResultadoDistMDFe(
            cstat="138",
            motivo=None,
            ambiente="2",
            ultimo_nsu=f"{52:015d}",
            max_nsu=f"{52:015d}",
            nsus=(),
        )
        with pytest.raises(dfe.ErroDistribuicao, match="51 NSUs sem documento"):
            servico._conferir_lote(passa, pedido=1, por_nsu=None)


class TestLoteIncoerente:
    @pytest.mark.parametrize(
        ("retorno", "nsu", "mensagem"),
        [
            (ret_dist("138", ult=3, maximo=3, nsus=(2, 1)), None, "ordem"),
            (ret_dist("138", ult=3, maximo=3, nsus=(1, 1)), None, "repetido"),
            (ret_dist("138", ult=3, maximo=2, nsus=(1,)), None, "incoerentes"),
            (ret_dist("138", ult=3, maximo=9, nsus=(4,)), None, "fora de"),
            (ret_dist("138", ult=60, maximo=60, nsus=(1, 60)), None, "mais do que cabe"),
            (ret_dist("138", ult=9, maximo=9, nsus=(8,)), "7", "devolveu outro NSU"),
        ],
    )
    async def test_nada_e_gravado(self, sessao_db, tenant_id, retorno, nsu, mensagem) -> None:
        with pytest.raises(dfe.ErroDistribuicao, match=mensagem):
            await _consultar(sessao_db, tenant_id, _Duble(retorno), nsu=nsu)
        await sessao_db.rollback()
        assert await _documentos(sessao_db, tenant_id) == []

    async def test_documento_num_137_com_ult_nsu_menor_que_o_pedido_e_recusado(
        self, sessao_db, tenant_id
    ) -> None:
        """`ultNSU` menor que o pedido só é aceito sem documento: um docZip ali estaria fora do intervalo."""
        duble = _Duble(
            ret_dist("138", ult=5, maximo=9, nsus=(1, 2, 3, 4, 5)),
            ret_dist("138", ult=4, maximo=9, nsus=(4,)),
        )
        await _consultar(sessao_db, tenant_id, duble)
        await sessao_db.commit()
        with pytest.raises(dfe.ErroDistribuicao, match="fora de"):
            await _consultar(sessao_db, tenant_id, duble)


class TestSemDocumentos:
    """NT MDF-e 2015.002 v1.03 §3.5: 137 no `distNSU` é "não existe documentos fiscais para o CNPJ/CPF"."""

    @pytest.mark.parametrize("ult", [0, 4])
    async def test_137_com_ult_nsu_menor_que_o_pedido_grava_a_espera_sem_voltar(
        self, sessao_db, tenant_id, ult
    ) -> None:
        duble = _Duble(
            ret_dist("138", ult=5, maximo=9, nsus=(1, 2, 3, 4, 5)),
            ret_dist("137", ult=ult, maximo=ult, motivo="Nenhum documento localizado"),
        )
        await _consultar(sessao_db, tenant_id, duble)
        await sessao_db.commit()

        resumo = await _consultar(sessao_db, tenant_id, duble)
        await sessao_db.commit()

        assert resumo.cstat == "137"
        assert resumo.ultimo_nsu == f"{5:015d}", "o NSU do controle não volta"
        # Regra comum do /v2: o maxNSU acompanha o retorno, nunca abaixo do último NSU do controle.
        assert resumo.max_nsu == f"{5:015d}"
        assert resumo.lacunas == ()
        assert resumo.proxima_consulta_em == AGORA + ESPERA
        assert resumo.motivo_espera == servico.SEM_DOCUMENTOS
        assert resumo.deve_continuar is False
        controle = await servico.ler_controle(
            sessao_db, tenant_id=tenant_id, cnpj=CNPJ, ambiente="2"
        )
        assert controle.ultimo_nsu == f"{5:015d}" and controle.ultimo_cstat == "137"
        # A espera vale: o próximo distNSU não sai.
        with pytest.raises(servico.EmEspera):
            await _consultar(sessao_db, tenant_id, duble, agora=AGORA + timedelta(minutes=10))
        assert len(duble.pedidos) == 2

    async def test_137_com_ult_nsu_adiante_nao_abre_lacuna(self, sessao_db, tenant_id) -> None:
        """Sem documento não há "primeiro NSU entregue": nada a contar, nada pendente."""
        duble = _Duble(
            ret_dist("138", ult=5, maximo=9, nsus=(1, 2, 3, 4, 5)),
            ret_dist("137", ult=9, maximo=9, motivo="Nenhum documento localizado"),
        )
        await _consultar(sessao_db, tenant_id, duble)
        resumo = await _consultar(sessao_db, tenant_id, duble)
        assert resumo.lacunas == ()
        assert resumo.ultimo_nsu == f"{9:015d}"
        assert resumo.motivo_espera == servico.SEM_DOCUMENTOS

    async def test_138_sem_documento_com_ult_nsu_menor_nao_volta(
        self, sessao_db, tenant_id
    ) -> None:
        """Regra 1 da distribuição comum: `ultNSU` menor que o pedido não faz o controle voltar."""
        duble = _Duble(
            ret_dist("138", ult=5, maximo=9, nsus=(1, 2, 3, 4, 5)),
            ret_dist("138", ult=3, maximo=9),
        )
        await _consultar(sessao_db, tenant_id, duble)
        resumo = await _consultar(sessao_db, tenant_id, duble)
        assert (resumo.ultimo_nsu, resumo.max_nsu) == (f"{5:015d}", f"{9:015d}")
        assert resumo.lacunas == () and resumo.proxima_consulta_em is None


class TestPrimeiroNsuEntregue:
    async def test_intervalo_antes_do_primeiro_entregue_nao_e_lacuna(
        self, sessao_db, tenant_id
    ) -> None:
        """NT §3.4/§3.5: pedido anterior ao primeiro disponível recebe "a partir do primeiro disponível".

        Os NSUs 6 a 8 expiraram (ou não existem): marcá-los como lacuna deixaria uma pendência que nunca fecha e
        a listagem nunca ficaria completa. Só o 11, entre entregues, é lacuna. Mesma regra 3 do `/v2`.
        """
        duble = _Duble(
            ret_dist("138", ult=5, maximo=12, nsus=(1, 2, 3, 4, 5)),
            ret_dist("138", ult=12, maximo=12, nsus=(9, 10, 12)),
        )
        await _consultar(sessao_db, tenant_id, duble)
        resumo = await _consultar(sessao_db, tenant_id, duble)
        assert resumo.lacunas == tuple(_n(11))
        assert resumo.ultimo_nsu == f"{12:015d}"

    async def test_lacuna_ja_pendente_continua_e_a_nova_comeca_no_entregue(
        self, sessao_db, tenant_id
    ) -> None:
        duble = _Duble(
            ret_dist("138", ult=3, maximo=20, nsus=(1, 3)),
            ret_dist("138", ult=10, maximo=20, nsus=(8, 10)),
        )
        await _consultar(sessao_db, tenant_id, duble)
        resumo = await _consultar(sessao_db, tenant_id, duble)
        assert resumo.lacunas == tuple(_n(2, 9))


class TestRetomada:
    async def test_falha_no_meio_do_lote_nao_deixa_nada_e_o_mesmo_pedido_grava_tudo(
        self, sessao_db, tenant_id, monkeypatch
    ) -> None:
        lote = ret_dist("138", ult=4, maximo=8, nsus=(1, 2, 3, 4))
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
            await _consultar(sessao_db, tenant_id, _Duble(lote))
        await sessao_db.rollback()
        monkeypatch.setattr(sessao_db, "add", original)

        assert inseridos == _n(1, 2, 3), (
            "a falha foi mesmo no meio: dois já tinham entrado na sessão"
        )
        assert await _documentos(sessao_db, tenant_id) == []
        assert (
            await servico.ler_controle(sessao_db, tenant_id=tenant_id, cnpj=CNPJ, ambiente="2")
            is None
        )

        duble = _Duble(lote)
        retomada = await _consultar(sessao_db, tenant_id, duble)
        await sessao_db.commit()
        assert duble.ultimo_pedido().findtext(f".//{{{NS_MDFE}}}ultNSU") == "0" * 15, (
            "retomou do mesmo NSU"
        )
        assert (retomada.gravados, retomada.repetidos) == (4, 0)
        assert await _documentos(sessao_db, tenant_id) == _n(1, 2, 3, 4)

        seguinte = _Duble(ret_dist("138", ult=4, maximo=8))
        await _consultar(sessao_db, tenant_id, seguinte)
        assert seguinte.ultimo_pedido().findtext(f".//{{{NS_MDFE}}}ultNSU") == f"{4:015d}"

    async def test_lote_inteiro_vai_num_flush_so(self, sessao_db, tenant_id, monkeypatch) -> None:
        await _consultar(sessao_db, tenant_id, _Duble(ret_dist("138", ult=1, maximo=9, nsus=(1,))))
        await sessao_db.commit()
        flushes: list[int] = []
        original = sessao_db.flush

        async def contar(*args, **kwargs):
            flushes.append(1)
            return await original(*args, **kwargs)

        monkeypatch.setattr(sessao_db, "flush", contar)
        lote = _Duble(ret_dist("138", ult=6, maximo=9, nsus=(2, 3, 4, 5, 6)))
        resumo = await _consultar(sessao_db, tenant_id, lote)
        assert resumo.gravados == 5
        assert len(flushes) == 1, "um flush para o lote inteiro (documentos + controle)"

    def test_resumo_nao_carrega_campo_sem_leitor(self) -> None:
        import dataclasses

        campos = {campo.name for campo in dataclasses.fields(servico.ResumoDistribuicao)}
        assert "nsus_gravados" not in campos

    async def test_falha_de_transporte_nao_cria_controle(self, sessao_db, tenant_id) -> None:
        class Caido:
            async def enviar(self, **_kwargs):
                raise TimeoutError("sem resposta")

        with pytest.raises(ErroTransporte):
            await _consultar(sessao_db, tenant_id, Caido())
        await sessao_db.rollback()
        assert (
            await servico.ler_controle(sessao_db, tenant_id=tenant_id, cnpj=CNPJ, ambiente="2")
            is None
        )


class TestEscopo:
    async def test_cnpj_ambiente_e_tenant_tem_nsu_proprio(self, sessao_db, tenant_id) -> None:
        from app.db.models.tenant import Tenant

        outro = Tenant(
            slug=f"outro-{uuid.uuid4().hex[:6]}", nome="Outro", api_key_prefix="x", api_key_hash="y"
        )
        sessao_db.add(outro)
        await sessao_db.flush()
        mesmo_lote = ret_dist("138", ult=2, maximo=2, nsus=(1, 2))
        filial = CNPJ[:8] + "000262"
        for tenant, cnpj, ambiente in (
            (tenant_id, CNPJ, "2"),
            (tenant_id, filial, "2"),
            (tenant_id, CNPJ, "1"),
            (outro.id, CNPJ, "2"),
        ):
            # O outro tenant divide as esperas do mesmo CNPJ: consulta depois delas.
            quando = AGORA + ESPERA if tenant == outro.id else AGORA
            resumo = await _consultar(
                sessao_db, tenant, _Duble(mesmo_lote), cnpj=cnpj, ambiente=ambiente, agora=quando
            )
            assert resumo.gravados == 2, (cnpj, ambiente)
        await sessao_db.commit()
        assert len(await servico.controles_do_tenant(sessao_db, tenant_id)) == 3
        assert len(await servico.controles_do_tenant(sessao_db, tenant_id, ambiente="1")) == 1
        assert len(await servico.documentos_do_tenant(sessao_db, tenant_id)) == 6
        assert len(await servico.documentos_do_tenant(sessao_db, tenant_id, cnpj=filial)) == 2
        assert len(await servico.documentos_do_tenant(sessao_db, tenant_id, ambiente="1")) == 2
        assert len(await servico.documentos_do_tenant(sessao_db, outro.id)) == 2


ROTA = "/v1/transportes/mdfe/distribuicao"


@pytest.fixture
def relogio(app_teste):
    estado = {"agora": AGORA}
    app_teste.dependency_overrides[rota.agora] = lambda: estado["agora"]
    app_teste.dependency_overrides[rota.relogio_da_resposta] = lambda: lambda: estado["agora"]
    yield estado
    app_teste.dependency_overrides.pop(rota.agora, None)


class TestRotas:
    async def test_consultar_grava_e_lista(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio
    ) -> None:
        autorizador_falso["respostas"] = [envelope(ret_dist("138", ult=3, maximo=5, nsus=(1, 3)))]
        resposta = await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["modo"] == "distNSU" and corpo["cnpj"] == CNPJ
        assert corpo["documentos_gravados"] == 2 and corpo["lacunas"] == _n(2)
        assert corpo["deve_continuar"] is True

        (enviado,) = autorizador_falso["enviados"]
        assert enviado["url"] == URL
        assert (
            enviado["acao"]
            == "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeDistribuicaoDFe/mdfeDistDFeInteresse"
        )
        assert enviado["versao"] == "1.2"
        pedido = etree.fromstring(enviado["corpo"]).find(f".//{{{NS_MDFE}}}distDFeInt")
        dfe.validar(etree.tostring(pedido), arquivo=dfe.SCHEMA_PEDIDO)
        assert b"mdfeCabecMsg" not in enviado["corpo"]

        recebidos = await cliente.get(f"{ROTA}/recebidos", headers=tenant_pronto["cabecalho"])
        assert recebidos.status_code == 200, recebidos.text
        assert [d["nsu"] for d in recebidos.json()["documentos"]] == _n(3, 1)
        assert recebidos.json()["documentos"][0]["schema"] == "procEventoMDFe_v3.00.xsd"
        assert recebidos.json()["documentos"][0]["chave"] == CHAVE

        controle = await cliente.get(
            f"{ROTA}/controle", params={"ambiente": "2"}, headers=tenant_pronto["cabecalho"]
        )
        assert controle.json()["controles"] == [
            {
                "cnpj": CNPJ,
                "ambiente": "2",
                "ultimo_nsu": f"{3:015d}",
                "max_nsu": f"{5:015d}",
                "lacunas": _n(2),
                "proxima_consulta_em": None,
                "motivo_espera": None,
                "ultimo_cstat": "138",
            }
        ]

        autorizador_falso["respostas"] = [envelope(ret_dist("138", ult=5, maximo=5, nsus=(2,)))]
        lacuna = await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO", "nsu": "2"}, headers=tenant_pronto["cabecalho"]
        )
        assert lacuna.json()["modo"] == "consNSU" and lacuna.json()["lacunas"] == []

    async def test_espera_gravada_e_429_sem_chamar(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio
    ) -> None:
        autorizador_falso["respostas"] = [envelope(ret_dist("137", ult=0, maximo=0))]
        primeira = await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        assert primeira.json()["proxima_consulta_em"] is not None

        relogio["agora"] = AGORA + timedelta(minutes=30)
        segunda = await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        assert segunda.status_code == 429, segunda.text
        assert segunda.json()["codigo"] == "DISTRIBUICAO_EM_ESPERA"
        assert segunda.json()["retryable"] is True
        assert segunda.json()["proxima_consulta_em"].startswith("2026-12-10T16:02:00")
        # Os dois extras do ErroDeCliente passam pelo handler real até o corpo problem+json.
        assert segunda.json()["motivo_espera"] == "sem_documentos"
        assert len(autorizador_falso["enviados"]) == 1

    async def test_lote_ilegivel_e_504_e_nada_gravado(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio
    ) -> None:
        autorizador_falso["respostas"] = [
            envelope(ret_dist("138", ult=1, maximo=1, nsus=(1,), conteudo={1: "!!"}))
        ]
        resposta = await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 504, resposta.text
        assert "nada gravado" in resposta.json()["detail"]
        controle = await cliente.get(f"{ROTA}/controle", headers=tenant_pronto["cabecalho"])
        assert controle.json()["controles"] == []

    async def test_falha_de_transporte_e_504(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio
    ) -> None:
        autorizador_falso["respostas"] = [envelope("<x/>")]
        autorizador_falso["erro"] = ErroTransporte("timeout")
        resposta = await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert resposta.json()["retryable"] is True

    async def test_soap_fault_e_502_autorizador_recusou_sem_gravar(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio
    ) -> None:
        """SOAP Fault é recusa do autorizador: 502 não retentável, nada gravado e o NSU não anda."""
        autorizador_falso["respostas"] = [
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b'<soap:Reason><soap:Text xml:lang="pt">certificado recusado</soap:Text></soap:Reason>'
            b"</soap:Fault></soap:Body></soap:Envelope>"
        ]
        resposta = await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 502, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_RECUSOU"
        assert resposta.json()["retryable"] is False
        assert "SOAP Fault" in resposta.json()["detail"]
        controle = await cliente.get(f"{ROTA}/controle", headers=tenant_pronto["cabecalho"])
        assert controle.json()["controles"] == []

    async def test_137_com_ult_nsu_menor_e_200_com_espera(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio
    ) -> None:
        """O que era 504 ("incoerente") é "sem documentos" (NT §3.5): 200, espera gravada, NSU parado."""
        autorizador_falso["respostas"] = [envelope(ret_dist("138", ult=5, maximo=5, nsus=(5,)))]
        primeira = await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        assert primeira.status_code == 200, primeira.text
        relogio["agora"] = AGORA + timedelta(hours=2)
        autorizador_falso["respostas"] = [
            envelope(ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"))
        ]
        resposta = await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo.pop("proxima_consulta_em").startswith("2026-12-10T18:02:00")
        assert corpo == {
            "cnpj": CNPJ,
            "ambiente": "2",
            "modo": "distNSU",
            "cstat": "137",
            "motivo": "Nenhum documento localizado",
            "ultimo_nsu": f"{5:015d}",
            "max_nsu": f"{5:015d}",
            "documentos_gravados": 0,
            "documentos_repetidos": 0,
            "lacunas": [],
            "motivo_espera": "sem_documentos",
            "deve_continuar": False,
        }

    async def test_circuito_aberto_e_504(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio, monkeypatch
    ) -> None:
        from app.core.circuit import CircuitoAberto

        async def aberto(*_args, **_kwargs):
            raise CircuitoAberto(30.0)

        monkeypatch.setattr(rota, "executar", aberto)
        resposta = await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 504, resposta.text
        assert "circuito aberto" in resposta.json()["detail"]

    async def test_cnpj_de_outra_base_e_422(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio
    ) -> None:
        resposta = await cliente.post(
            f"{ROTA}/consultar",
            json={"uf": "GO", "cnpj": "11444777000161"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
        assert autorizador_falso["enviados"] == []

    async def test_sem_endpoint_e_501(
        self, cliente, tenant_pronto, autorizador_falso, relogio
    ) -> None:
        resposta = await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 501, resposta.text
        assert "MDFeDistribuicaoDFe" in resposta.json()["detail"]

    async def test_outro_tenant_nao_ve_o_que_chegou(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        autorizador_falso["respostas"] = [envelope(ret_dist("138", ult=1, maximo=1, nsus=(1,)))]
        await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        outro = await tenant_com_escopo(cliente)
        recebidos = await cliente.get(f"{ROTA}/recebidos", headers=outro["cabecalho"])
        controle = await cliente.get(f"{ROTA}/controle", headers=outro["cabecalho"])
        assert recebidos.json() == {"total": 0, "documentos": []}
        assert controle.json() == {"controles": []}

    async def test_filtros_da_listagem(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio
    ) -> None:
        autorizador_falso["respostas"] = [envelope(ret_dist("138", ult=2, maximo=2, nsus=(1, 2)))]
        await cliente.post(
            f"{ROTA}/consultar", json={"uf": "GO"}, headers=tenant_pronto["cabecalho"]
        )
        cabecalho = tenant_pronto["cabecalho"]
        assert (
            await cliente.get(f"{ROTA}/recebidos", params={"ambiente": "1"}, headers=cabecalho)
        ).json()["total"] == 0
        assert (
            await cliente.get(
                f"{ROTA}/recebidos", params={"cnpj": CNPJ, "limite": 1}, headers=cabecalho
            )
        ).json()["total"] == 1

    async def test_sem_credencial_e_401(self, cliente) -> None:
        assert (await cliente.get(f"{ROTA}/controle")).status_code == 401


async def test_onb_221_678_do_mdfe_conta_da_resposta_mais_a_folga_e_barra_a_rota(
    cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio
) -> None:
    cab = tenant_pronto["cabecalho"]
    autorizador_falso["respostas"] = [
        envelope(ret_dist("678", ult=500, maximo=500, motivo="Rejeicao: Consumo indevido"))
    ]
    resposta = await cliente.post(f"{ROTA}/consultar", json={"uf": "GO"}, headers=cab)
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["ultimo_nsu"] == "0" * 15

    relogio["agora"] = AGORA + timedelta(hours=1, minutes=1)
    barrada = await cliente.post(f"{ROTA}/consultar", json={"uf": "GO", "nsu": "7"}, headers=cab)
    assert barrada.status_code == 429 and barrada.json()["motivo_espera"] == "consumo_indevido"
    assert barrada.json()["proxima_consulta_em"] == (AGORA + ESPERA).isoformat()
    assert len(autorizador_falso["enviados"]) == 1


async def test_onb_221_137_do_mdfe_conta_depois_da_resposta_e_nao_do_inicio(
    cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, relogio
) -> None:
    cab = tenant_pronto["cabecalho"]

    class Lento(list):
        """Registro dos envios que avança o relógio: a resposta chega 40 s depois do começo."""

        def append(self, envio: object) -> None:
            relogio["agora"] = AGORA + timedelta(seconds=40)
            super().append(envio)

    autorizador_falso["enviados"] = Lento()
    autorizador_falso["respostas"] = [envelope(ret_dist("137", ult=0, maximo=0))]
    resposta = await cliente.post(f"{ROTA}/consultar", json={"uf": "GO"}, headers=cab)

    assert resposta.status_code == 200, resposta.text
    fim = AGORA + timedelta(seconds=40) + ESPERA
    assert resposta.json()["proxima_consulta_em"] == fim.isoformat().replace("+00:00", "Z")


async def test_onb_221_certificado_vencido_nao_pega_a_vez_do_mdfe(
    cliente, catalogo_mdfe, sessao_db
) -> None:
    """Com o transporte de verdade (a rede está barrada pela suíte): o A1 vencido recusa antes de qualquer marca."""
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    enviado = await cliente.post(
        "/v1/me/certificados",
        headers=cab,
        files={"arquivo": ("c.pfx", gerar_pfx(dias_validade=-1), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "vencido"},
    )
    assert enviado.status_code in (200, 201), enviado.text

    resposta = await cliente.post(f"{ROTA}/consultar", json={"uf": "GO"}, headers=cab)

    assert resposta.status_code == 422 and resposta.json()["codigo"] == "CERTIFICADO_VENCIDO"
    assert (await sessao_db.scalar(text("SELECT count(*) FROM dfe_uso_por_interessado"))) == 0


def test_constantes_do_servico_conferem_com_a_nt() -> None:
    """NT MDF-e 2015.002 §2.1.2 (namespace, mdfeDadosMsg, SOAP 1.2) e §3 (método mdfeDistDFeInteresse)."""
    assert dfe.SERVICO.ns_servico == "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeDistribuicaoDFe"
    assert f"{dfe.SERVICO.ns_servico}/mdfeDistDFeInteresse" == dfe.SERVICO.acao
    assert (dfe.SERVICO.elemento_dados, dfe.SERVICO.soap_versao) == ("mdfeDadosMsg", "1.2")
    assert dfe.SERVICO.elemento_operacao is None, "NT §2.1.2: mdfeDadosMsg direto no Body"


def test_relogio_da_rota_tem_fuso() -> None:
    assert rota.agora().tzinfo is not None
