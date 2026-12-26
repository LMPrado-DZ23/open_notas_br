"""Persistência do DF-e: sem duplicata sob reprocessamento e sem lacuna de NSU.

Os dois critérios de aceite da F19 estão aqui:

- **duplicata**: o mesmo lote gravado duas vezes não cria linha nova (nem estoura erro de `UNIQUE`);
- **lacuna**: o controle segue o `ultNSU` devolvido pelo autorizador, e o que faltou entre ele e o `maxNSU`
  aparece em `lacunas` para ser fechado com `consNSU`.

Também se prova o que seria silencioso: `chave_do_xml` acha a chave quando o XML traz, e devolve `None` quando não
traz — em vez de inventar uma.
"""

from __future__ import annotations

import base64
import gzip

import pytest
from app.db.models.invoice import DfeControle, DfeDocumento
from app.db.models.tenant import Tenant
from app.nfe.dfe import DocumentoDFe, ResultadoDistDFe, interpretar_retorno
from app.nfe.dfe_repositorio import (
    NSU_INICIAL,
    chave_do_xml,
    controle_do_par,
    documentos_do_tenant,
    guardar,
)
from sqlalchemy import func, select

from tests.test_fase2_certificado import CNPJ as CNPJ_DO_A1

NS = "http://www.portalfiscal.inf.br/nfe"
CHAVE = "52261211222333000181550010000000011000000019"


def retorno(*, ult_nsu: str, max_nsu: str, documentos: tuple[tuple[str, bytes], ...] = ()) -> bytes:
    lote = ""
    if documentos:
        itens = "".join(
            f'<docZip NSU="{nsu}" schema="resNFe_v1.01.xsd">'
            f"{base64.b64encode(gzip.compress(xml)).decode()}</docZip>"
            for nsu, xml in documentos
        )
        lote = f"<loteDistDFeInt>{itens}</loteDistDFeInt>"
    return (
        f'<retDistDFeInt xmlns="{NS}" versao="1.01"><tpAmb>2</tpAmb><verAplic>AN</verAplic>'
        f"<cStat>138</cStat><xMotivo>Documento localizado</xMotivo>"
        f"<dhResp>2026-12-03T10:00:00-03:00</dhResp><ultNSU>{ult_nsu}</ultNSU>"
        f"<maxNSU>{max_nsu}</maxNSU>{lote}</retDistDFeInt>"
    ).encode()


def res_nfe(chave: str = CHAVE) -> bytes:
    return f'<resNFe xmlns="{NS}"><chNFe>{chave}</chNFe></resNFe>'.encode()


async def _tenant(sessao_db) -> Tenant:
    tenant = Tenant(
        slug="dfe-teste", nome="DF-e Teste", api_key_prefix="dfe", api_key_hash="hash-dfe"
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


class TestControle:
    async def test_cria_no_inicial(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        controle = await controle_do_par(sessao_db, tenant.id, cnpj=CNPJ_DO_A1, ambiente="2")
        assert controle.ultimo_nsu == NSU_INICIAL
        assert controle.max_nsu == NSU_INICIAL

    async def test_reaproveita_o_existente(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        primeiro = await controle_do_par(sessao_db, tenant.id, cnpj=CNPJ_DO_A1, ambiente="2")
        segundo = await controle_do_par(sessao_db, tenant.id, cnpj=CNPJ_DO_A1, ambiente="2")
        assert primeiro.id == segundo.id


class TestGuardar:
    async def test_grava_documento_e_avanca_o_controle(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        resultado = interpretar_retorno(
            retorno(
                ult_nsu="000000000000001",
                max_nsu="000000000000001",
                documentos=(("000000000000001", res_nfe()),),
            )
        )

        resumo = await guardar(
            sessao_db, tenant_id=tenant.id, cnpj=CNPJ_DO_A1, ambiente="2", resultado=resultado
        )

        assert resumo.novos == 1
        assert resumo.repetidos == 0
        assert resumo.ultimo_nsu == "000000000000001"
        assert resumo.ha_lacuna is False

        documentos = await documentos_do_tenant(sessao_db, tenant.id)
        assert len(documentos) == 1
        assert documentos[0].chave == CHAVE

    async def test_reprocessar_nao_duplica(self, sessao_db) -> None:
        """O mesmo lote duas vezes: uma linha e um `repetido`, não erro de UNIQUE."""
        tenant = await _tenant(sessao_db)
        resultado = interpretar_retorno(
            retorno(
                ult_nsu="000000000000002",
                max_nsu="000000000000002",
                documentos=(("000000000000002", res_nfe()),),
            )
        )
        await guardar(
            sessao_db, tenant_id=tenant.id, cnpj=CNPJ_DO_A1, ambiente="2", resultado=resultado
        )
        resumo = await guardar(
            sessao_db, tenant_id=tenant.id, cnpj=CNPJ_DO_A1, ambiente="2", resultado=resultado
        )

        assert resumo.novos == 0
        assert resumo.repetidos == 1
        assert len(await documentos_do_tenant(sessao_db, tenant.id)) == 1

    async def test_lacuna_aparece_quando_autorizador_pula_nsu(self, sessao_db) -> None:
        """`ultNSU` 3 com `maxNSU` 5 e sem os NSUs 4 e 5: a lacuna é dita, não escondida."""
        tenant = await _tenant(sessao_db)
        resultado = ResultadoDistDFe(
            cstat="138",
            motivo="ok",
            ultimo_nsu="000000000000003",
            max_nsu="000000000000005",
            documentos=(DocumentoDFe(nsu="000000000000003", schema="resNFe", xml=res_nfe()),),
            nsus=tuple(
                d.nsu
                for d in (DocumentoDFe(nsu="000000000000003", schema="resNFe", xml=res_nfe()),)
            ),
        )

        resumo = await guardar(
            sessao_db, tenant_id=tenant.id, cnpj=CNPJ_DO_A1, ambiente="2", resultado=resultado
        )

        assert resumo.lacunas == ("4", "5")
        assert resumo.ha_lacuna is True

    async def test_controle_nao_recua(self, sessao_db) -> None:
        """Resposta antiga (ultNSU menor) não faz o controle voltar."""
        tenant = await _tenant(sessao_db)
        await guardar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=ResultadoDistDFe(
                cstat="138",
                motivo="ok",
                ultimo_nsu="000000000000010",
                max_nsu="000000000000010",
                nsus=(),
            ),
        )
        resumo = await guardar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=ResultadoDistDFe(
                cstat="137",
                motivo="sem",
                ultimo_nsu="000000000000004",
                max_nsu="000000000000004",
                nsus=(),
            ),
        )
        assert resumo.ultimo_nsu == "000000000000010"
        assert resumo.max_nsu == "000000000000010"

    async def test_nsu_invalido_vira_inicial(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        resultado = ResultadoDistDFe(
            cstat="137", motivo="sem", ultimo_nsu="abc", max_nsu="xyz", nsus=()
        )
        resumo = await guardar(
            sessao_db, tenant_id=tenant.id, cnpj=CNPJ_DO_A1, ambiente="2", resultado=resultado
        )
        assert resumo.ultimo_nsu == NSU_INICIAL

    async def test_documento_sem_chave_e_guardado_assim(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        resultado = interpretar_retorno(
            retorno(
                ult_nsu="000000000000007",
                max_nsu="000000000000007",
                documentos=(("000000000000007", f'<resNFe xmlns="{NS}"/>'.encode()),),
            )
        )
        await guardar(
            sessao_db, tenant_id=tenant.id, cnpj=CNPJ_DO_A1, ambiente="2", resultado=resultado
        )
        documentos = await documentos_do_tenant(sessao_db, tenant.id)
        assert documentos[0].chave is None

    async def test_isolamento_entre_tenants(self, sessao_db) -> None:
        primeiro = await _tenant(sessao_db)
        segundo = Tenant(
            slug="dfe-outro", nome="Outro", api_key_prefix="out", api_key_hash="hash-out"
        )
        sessao_db.add(segundo)
        await sessao_db.commit()

        resultado = interpretar_retorno(
            retorno(
                ult_nsu="000000000000001",
                max_nsu="000000000000001",
                documentos=(("000000000000001", res_nfe()),),
            )
        )
        await guardar(
            sessao_db, tenant_id=primeiro.id, cnpj=CNPJ_DO_A1, ambiente="2", resultado=resultado
        )

        assert await documentos_do_tenant(sessao_db, segundo.id) == []
        controle = await sessao_db.scalar(
            select(DfeControle).where(DfeControle.tenant_id == segundo.id)
        )
        assert controle is None


class TestChaveDoXml:
    def test_acha_chave(self) -> None:
        assert chave_do_xml(res_nfe()) == CHAVE

    def test_acha_chave_de_evento(self) -> None:
        xml = f'<resEvento xmlns="{NS}"><chNFe>{CHAVE}</chNFe></resEvento>'.encode()
        assert chave_do_xml(xml) == CHAVE

    def test_sem_chave(self) -> None:
        assert chave_do_xml(f'<resNFe xmlns="{NS}"/>'.encode()) is None

    def test_xml_invalido(self) -> None:
        assert chave_do_xml(b"<resNFe") is None

    def test_chave_com_tamanho_errado(self) -> None:
        assert chave_do_xml(f'<resNFe xmlns="{NS}"><chNFe>123</chNFe></resNFe>'.encode()) is None


class TestListagem:
    async def test_ordena_do_maior_nsu(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        resultado = interpretar_retorno(
            retorno(
                ult_nsu="000000000000002",
                max_nsu="000000000000002",
                documentos=(
                    ("000000000000001", res_nfe()),
                    ("000000000000002", res_nfe()),
                ),
            )
        )
        await guardar(
            sessao_db, tenant_id=tenant.id, cnpj=CNPJ_DO_A1, ambiente="2", resultado=resultado
        )
        documentos = await documentos_do_tenant(sessao_db, tenant.id)
        assert [documento.nsu for documento in documentos] == [
            "000000000000002",
            "000000000000001",
        ]

    async def test_limite(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        resultado = interpretar_retorno(
            retorno(
                ult_nsu="000000000000003",
                max_nsu="000000000000003",
                documentos=tuple((f"00000000000000{indice}", res_nfe()) for indice in (1, 2, 3)),
            )
        )
        await guardar(
            sessao_db, tenant_id=tenant.id, cnpj=CNPJ_DO_A1, ambiente="2", resultado=resultado
        )
        assert len(await documentos_do_tenant(sessao_db, tenant.id, limite=2)) == 2


@pytest.mark.parametrize("nsu", ["1", "000000000000001"])
def test_normalizacao_aceita_variacoes(nsu: str) -> None:
    """NSU curto é completado com zeros: a chave única do banco usa sempre 15 dígitos."""
    from app.nfe.dfe_repositorio import _normalizar

    assert _normalizar(nsu) == "000000000000001"


NSU_ABSURDO = "999999999999999"


async def _contagens(sessao_db, tenant_id) -> tuple[int, DfeControle | None]:
    documentos = await sessao_db.scalar(
        select(func.count()).select_from(DfeDocumento).where(DfeDocumento.tenant_id == tenant_id)
    )
    controle = await sessao_db.scalar(select(DfeControle).where(DfeControle.tenant_id == tenant_id))
    return documentos, controle


def _lote(*nsus: int, ult: str, max_nsu: str | None = None) -> ResultadoDistDFe:
    return ResultadoDistDFe(
        cstat="138",
        motivo="ok",
        ultimo_nsu=ult,
        max_nsu=max_nsu or ult,
        documentos=tuple(
            DocumentoDFe(nsu=f"{nsu:015d}", schema="resNFe", xml=res_nfe()) for nsu in nsus
        ),
        nsus=tuple(
            d.nsu
            for d in tuple(
                DocumentoDFe(nsu=f"{nsu:015d}", schema="resNFe", xml=res_nfe()) for nsu in nsus
            )
        ),
    )


class TestLoteInconsistente:
    async def test_ultnsu_absurdo_recusa_o_lote_inteiro_sem_gravar(self, sessao_db) -> None:
        """Salto de 10^15 entre o NSU pedido e o `ultNSU`: recusa na hora, sem documento nem controle."""
        import time

        from app.nfe.dfe import LoteDFeInconsistente

        tenant = await _tenant(sessao_db)
        tenant_id = tenant.id  # o rollback expira o objeto; o id fica guardado antes
        inicio = time.perf_counter()
        with pytest.raises(LoteDFeInconsistente):
            await guardar(
                sessao_db,
                tenant_id=tenant_id,
                cnpj=CNPJ_DO_A1,
                ambiente="2",
                resultado=_lote(1, 2, ult=NSU_ABSURDO),
                nsu_pedido=NSU_INICIAL,
            )
        assert time.perf_counter() - inicio < 2.0
        await sessao_db.rollback()

        documentos, controle = await _contagens(sessao_db, tenant_id)
        assert documentos == 0
        assert controle is None

    async def test_recusa_nao_mexe_no_controle_existente(self, sessao_db) -> None:
        from app.nfe.dfe import LoteDFeInconsistente

        tenant = await _tenant(sessao_db)
        tenant_id = tenant.id  # o rollback expira o objeto; o id fica guardado antes
        await guardar(
            sessao_db,
            tenant_id=tenant_id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=_lote(1, 2, ult="000000000000002"),
        )
        await sessao_db.commit()

        with pytest.raises(LoteDFeInconsistente):
            await guardar(
                sessao_db,
                tenant_id=tenant_id,
                cnpj=CNPJ_DO_A1,
                ambiente="2",
                resultado=_lote(3, ult=NSU_ABSURDO),
            )
        await sessao_db.rollback()

        documentos, controle = await _contagens(sessao_db, tenant_id)
        assert documentos == 2
        assert controle is not None
        assert controle.ultimo_nsu == "000000000000002"
        assert controle.max_nsu == "000000000000002"

    async def test_max_nsu_absurdo_nao_trava_e_a_lista_tem_teto(self, sessao_db) -> None:
        """`maxNSU` é o que ainda falta buscar: aceito, mas a lista de pendentes para no teto do lote."""
        tenant = await _tenant(sessao_db)
        tenant_id = tenant.id  # o rollback expira o objeto; o id fica guardado antes
        resumo = await guardar(
            sessao_db,
            tenant_id=tenant_id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=_lote(1, ult="000000000000001", max_nsu=NSU_ABSURDO),
            nsu_pedido=NSU_INICIAL,
        )
        assert resumo.novos == 1
        assert resumo.max_nsu == NSU_ABSURDO
        assert resumo.lacunas == tuple(str(n) for n in range(2, 52))
        assert resumo.lacunas_total == int(NSU_ABSURDO) - 1
        assert resumo.lacunas_truncadas is True


class TestLacunaLegitima:
    async def test_lacuna_dentro_do_limite_grava_e_aponta_o_nsu(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        tenant_id = tenant.id  # o rollback expira o objeto; o id fica guardado antes
        resumo = await guardar(
            sessao_db,
            tenant_id=tenant_id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=_lote(1, 2, 4, 5, ult="000000000000005"),
            nsu_pedido=NSU_INICIAL,
        )
        assert resumo.novos == 4
        assert resumo.ultimo_nsu == "000000000000005"
        assert resumo.lacunas == ("3",)

    async def test_retomada_apos_falha_no_meio_do_lote(self, sessao_db, monkeypatch) -> None:
        """Falha no meio da gravação desfaz o lote; repetir o mesmo lote grava tudo, e o `consNSU` fecha o buraco."""
        from app.nfe import dfe_repositorio

        tenant = await _tenant(sessao_db)
        tenant_id = tenant.id  # o rollback expira o objeto; o id fica guardado antes
        original = dfe_repositorio.chave_do_xml
        chamadas = {"n": 0}

        def falha_no_segundo(xml: bytes) -> str | None:
            chamadas["n"] += 1
            if chamadas["n"] == 2:
                raise RuntimeError("queda no meio do lote")
            return original(xml)

        monkeypatch.setattr(dfe_repositorio, "chave_do_xml", falha_no_segundo)
        lote = _lote(1, 2, 4, ult="000000000000004")
        with pytest.raises(RuntimeError, match="meio do lote"):
            await guardar(
                sessao_db,
                tenant_id=tenant_id,
                cnpj=CNPJ_DO_A1,
                ambiente="2",
                resultado=lote,
                nsu_pedido=NSU_INICIAL,
            )
        await sessao_db.rollback()
        assert await _contagens(sessao_db, tenant_id) == (0, None)

        monkeypatch.setattr(dfe_repositorio, "chave_do_xml", original)
        resumo = await guardar(
            sessao_db,
            tenant_id=tenant_id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=lote,
            nsu_pedido=NSU_INICIAL,
        )
        await sessao_db.commit()
        assert resumo.novos == 3
        assert resumo.lacunas == ("3",)

        # `consNSU` do buraco: a resposta pontual não recua o controle e não abre lacuna nova.
        fechado = await guardar(
            sessao_db,
            tenant_id=tenant_id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=_lote(3, ult="000000000000003"),
        )
        await sessao_db.commit()
        assert fechado.novos == 1
        assert fechado.lacunas == ()
        assert fechado.ultimo_nsu == "000000000000004"
        documentos, _ = await _contagens(sessao_db, tenant_id)
        assert documentos == 4


class TestTetoDaRespostaDeLacunas:
    """A lista sai com no máximo um lote (50), e o total pela conta diz quando ela foi truncada."""

    async def test_lacunas_do_lote_mais_pendentes_nao_passam_de_50(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        # 50 faltando dentro do lote (o máximo aceito) + 150 pendentes até o maxNSU.
        resumo = await guardar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=_lote(ult="000000000000050", max_nsu="000000000000200"),
            nsu_pedido=NSU_INICIAL,
        )
        assert resumo.lacunas == tuple(str(n) for n in range(1, 51))
        assert resumo.lacunas_total == 200
        assert resumo.lacunas_truncadas is True

    async def test_sem_truncamento_o_total_e_o_tamanho_da_lista(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        resumo = await guardar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=_lote(1, 2, 4, 5, ult="000000000000005", max_nsu="000000000000007"),
            nsu_pedido=NSU_INICIAL,
        )
        assert resumo.lacunas == ("3", "6", "7")
        assert resumo.lacunas_total == 3
        assert resumo.lacunas_truncadas is False


class TestRepeticaoDeIntervaloJaGravado:
    """Repetir um intervalo já gravado: o NSU ilegível desta resposta pode estar no banco de antes."""

    async def _grava_um_a_cinco(self, sessao_db, tenant_id) -> None:
        await guardar(
            sessao_db,
            tenant_id=tenant_id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=_lote(1, 2, 3, 4, 5, ult="000000000000005"),
            nsu_pedido=NSU_INICIAL,
        )
        await sessao_db.commit()

    async def test_nsu_ja_gravado_nao_volta_como_lacuna(self, sessao_db) -> None:
        tenant = await _tenant(sessao_db)
        await self._grava_um_a_cinco(sessao_db, tenant.id)

        # Mesmo intervalo de novo, com o docZip do NSU 3 descartado na leitura (ilegível).
        resumo = await guardar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=_lote(1, 2, 4, 5, ult="000000000000005"),
            nsu_pedido=NSU_INICIAL,
        )
        assert "3" not in resumo.lacunas
        assert resumo.lacunas == ()
        assert resumo.lacunas_total == 0
        assert resumo.lacunas_truncadas is False
        assert resumo.repetidos == 4

    async def test_nsu_gravado_por_outro_tenant_nao_esconde_a_lacuna(self, sessao_db) -> None:
        outro = Tenant(
            slug="dfe-vizinho", nome="Vizinho", api_key_prefix="viz", api_key_hash="hash-viz"
        )
        sessao_db.add(outro)
        await sessao_db.commit()
        await self._grava_um_a_cinco(sessao_db, outro.id)

        tenant = await _tenant(sessao_db)
        resumo = await guardar(
            sessao_db,
            tenant_id=tenant.id,
            cnpj=CNPJ_DO_A1,
            ambiente="2",
            resultado=_lote(1, 2, 4, 5, ult="000000000000005"),
            nsu_pedido=NSU_INICIAL,
        )
        assert resumo.lacunas == ("3",)
        assert resumo.lacunas_total == 1
        assert resumo.lacunas_truncadas is False

    async def test_lote_inconsistente_continua_recusado_mesmo_com_o_intervalo_gravado(
        self, sessao_db
    ) -> None:
        """NT 2014.002 §3.5 e §3.6: o AN gera NSU sem lacuna e entrega no máximo 50 por lote.

        Um lote cujo `ultNSU` salta mais que isso é inconsistente pelo que *ele* diz, não pelo que o banco
        já tem: o que está gravado só filtra a lista de lacunas, não legitima a resposta.
        """
        from app.nfe.dfe import LoteDFeInconsistente

        tenant = await _tenant(sessao_db)
        tenant_id = tenant.id
        await self._grava_um_a_cinco(sessao_db, tenant_id)

        with pytest.raises(LoteDFeInconsistente):
            await guardar(
                sessao_db,
                tenant_id=tenant_id,
                cnpj=CNPJ_DO_A1,
                ambiente="2",
                resultado=_lote(1, 2, 4, 5, ult=NSU_ABSURDO),
                nsu_pedido=NSU_INICIAL,
            )
        await sessao_db.rollback()
        documentos, controle = await _contagens(sessao_db, tenant_id)
        assert documentos == 5
        assert controle is not None and controle.ultimo_nsu == "000000000000005"
