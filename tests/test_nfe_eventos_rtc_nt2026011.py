"""Eventos da NT 2026.011-RTC v1.00 (PL 010i v1.02): 211122 e 211134, datas do cronograma e pendências nomeadas.

Fonte: `sources/oficiais/nfe-rtc-v161-2026-12-14/NT-2026.011-RTC-v1.00.pdf` (manifesto `F-NFE-NT-2026-011-RTC-V1-00`).
Nada é transmitido: o envio usa transporte falso em processo.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from app.certificates.cofre import CertificadoA1
from app.core.schemas import raiz_schemas
from app.db.models.tenant import Tenant
from app.nfe import eventos_rtc_servico
from app.nfe.eventos_rtc import (
    DISPONIBILIDADE,
    EVENTOS,
    EVENTOS_PENDENTES,
    PASTA,
    ErroEventoRTC,
    assinar_env_evento,
    montar_env_evento,
    montar_evento,
    montar_proc_evento,
)
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfe_eventos_rtc import CHAVE, CNPJ

NS = "http://www.portalfiscal.inf.br/nfe"
DH = "2027-01-18T10:00:00-03:00"
NOVOS_SEM_SCHEMA = {
    "112124", "112160", "211114", "211118", "211144", "211154", "211158", "211170", "211180", "211190",
}  # fmt: skip


@pytest.fixture(scope="module")
def certificado():
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _evento(tipo: str, **extra):
    base: dict[str, object] = {
        "tipo": tipo,
        "chave": CHAVE,
        "cnpj": CNPJ,
        "uf": "GO",
        "ambiente": "1",
        "dh_evento": DH,
    }
    if tipo == "211122":
        base["creditos_cbs"] = {"1": "12.30", "2": "0.70"}
    if tipo == "211134":
        base["ind_aceitacao"] = "1"
    base.update(extra)
    return montar_evento(**base)  # type: ignore[arg-type]


def _det(evento) -> etree._Element:
    return evento.find(f"{{{NS}}}infEvento/{{{NS}}}detEvento")


def test_os_catorze_eventos_novos_estao_implementados_ou_pendentes_com_motivo():
    novos = NOVOS_SEM_SCHEMA | {"211122", "211134", "412150", "412154"}
    assert len(novos) == 14
    for tipo in novos:
        assert (
            tipo in EVENTOS
            or "NT 2026.011" in EVENTOS_PENDENTES[tipo]
            or "Fisco" in EVENTOS_PENDENTES[tipo]
        )
    for tipo in NOVOS_SEM_SCHEMA:
        assert not (raiz_schemas() / PASTA / f"e{tipo}_v1.00.xsd").exists()  # a pendência é real
    for tipo in ("412150", "412154"):
        assert (raiz_schemas() / PASTA / f"e{tipo}_v1.00.xsd").exists() and tipo not in EVENTOS


def test_211122_vai_ao_ambiente_nacional_com_um_grupo_por_item():
    evento = _evento("211122", tipo_autor="2")
    inf = evento.find(f"{{{NS}}}infEvento")
    assert inf.findtext(f"{{{NS}}}cOrgao") == "91"  # P23-10 (1355): autorizado no AN
    det = _det(evento)
    assert det.findtext(f"{{{NS}}}cOrgaoAutor") == "52" and det.findtext(f"{{{NS}}}tpAutor") == "2"
    creditos = det.findall(f"{{{NS}}}gCreditoCBS")
    assert [(g.get("nItem"), g.findtext(f"{{{NS}}}vCredCBS")) for g in creditos] == [
        ("1", "12.30"),
        ("2", "0.70"),
    ]


def test_211134_aceite_do_destinatario():
    det = _det(_evento("211134", ind_aceitacao="0"))
    assert det.findtext(f"{{{NS}}}tpAutor") == "2" and det.findtext(f"{{{NS}}}indAceitacao") == "0"
    with pytest.raises(ErroEventoRTC, match=r"tpAutor .* não é aceito"):
        _evento("211134", tipo_autor="1")
    with pytest.raises(ErroEventoRTC, match="indAceitacao"):
        _evento("211134", ind_aceitacao="2")


def test_211122_exige_credito_e_autor_valido():
    with pytest.raises(ErroEventoRTC, match="gCreditoCBS"):
        _evento("211122", creditos_cbs={})
    with pytest.raises(ErroEventoRTC, match=r"tpAutor .* não é aceito"):
        _evento("211122", tipo_autor="3")
    with pytest.raises(ErroEventoRTC, match=r"tpAutor .* não é aceito"):
        _evento("112150", tipo_autor="2", data_previsao_entrega="2027-02-01")


@pytest.mark.parametrize(
    ("ambiente", "antes", "dia"),
    [("1", "2027-01-17", "2027-01-18"), ("2", "2027-01-10", "2027-01-11")],
)
@pytest.mark.parametrize("tipo", ["211122", "211134"])
def test_disponibilidade_pelo_cronograma(tipo, ambiente, antes, dia):
    assert DISPONIBILIDADE[tipo][int(ambiente == "1")].isoformat() == dia
    with pytest.raises(ErroEventoRTC, match="disponível a partir"):
        _evento(tipo, ambiente=ambiente, dh_evento=f"{antes}T23:59:59-03:00")
    assert _evento(tipo, ambiente=ambiente, dh_evento=f"{dia}T00:00:00-03:00") is not None


def test_112110_em_producao_so_a_partir_de_2028():
    """P01-01 (1354) da NT 2026.011, seção 2.3.3; homologação não tem a restrição."""
    with pytest.raises(ErroEventoRTC, match="2028"):
        _evento("112110", dh_evento="2027-12-31T23:00:00-03:00")
    assert _evento("112110", dh_evento="2028-01-01T00:00:00-03:00") is not None
    assert _evento("112110", ambiente="2", dh_evento="2027-06-01T00:00:00-03:00") is not None


def _ret(cstat: str = "135") -> bytes:
    return (
        f'<retEnvEvento xmlns="{NS}" versao="1.00"><idLote>1</idLote><tpAmb>1</tpAmb><verAplic>AN_1</verAplic>'
        f"<cOrgao>91</cOrgao><cStat>128</cStat><xMotivo>Lote processado</xMotivo>"
        f'<retEvento versao="1.00"><infEvento><tpAmb>1</tpAmb><verAplic>AN_1</verAplic><cOrgao>91</cOrgao>'
        f"<cStat>{cstat}</cStat><xMotivo>Evento registrado</xMotivo><chNFe>{CHAVE}</chNFe>"
        f"<tpEvento>211122</tpEvento><nSeqEvento>1</nSeqEvento><dhRegEvento>{DH}</dhRegEvento>"
        f"<nProt>191270000000001</nProt></infEvento></retEvento></retEnvEvento>"
    ).encode()


@pytest.mark.parametrize("tipo", ["211122", "211134"])
def test_lote_assinado_e_proc_evento_validam_no_xsd(tipo, certificado):
    assinado = assinar_env_evento(montar_env_evento((_evento(tipo),), id_lote="1"), certificado)
    proc = montar_proc_evento(assinado, _ret())
    raiz = etree.fromstring(proc)
    assert raiz.tag == f"{{{NS}}}procEventoNFe"
    assert (
        raiz.findtext(f".//{{{NS}}}retEvento/{{{NS}}}infEvento/{{{NS}}}nProt") == "191270000000001"
    )


def test_proc_evento_recusa_retorno_sem_registro_ou_estrutura(certificado):
    assinado = assinar_env_evento(montar_env_evento((_evento("211134"),), id_lote="1"), certificado)
    with pytest.raises(ErroEventoRTC, match="cStat 494"):
        montar_proc_evento(assinado, _ret("494"))
    with pytest.raises(ErroEventoRTC, match="retEvento"):
        montar_proc_evento(assinado, f'<retEnvEvento xmlns="{NS}"/>'.encode())
    with pytest.raises(ErroEventoRTC, match="DOCTYPE"):
        montar_proc_evento(assinado, b"<!DOCTYPE x><x/>")
    sem_assinatura = montar_env_evento((_evento("211134"),), id_lote="1")
    with pytest.raises(ErroEventoRTC, match="procEventoNFe recusado"):
        montar_proc_evento(sem_assinatura, _ret())


@pytest.fixture
async def tenant_rtc(sessao_db) -> Tenant:
    tenant = Tenant(
        slug=f"rtc-{uuid.uuid4().hex[:8]}",
        nome="RTC LTDA",
        api_key_prefix="rtc1",
        api_key_hash="7" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


async def test_211122_enviado_pelo_transporte_falso(
    tenant_rtc, sessao_db, certificado, monkeypatch
):
    """Monta, assina, envia (transporte falso) e persiste só o aceito; o XML vai para o AN (cOrgao 91)."""
    enviados: list[bytes] = []

    async def chamar(self, *, url, xml_fiscal, servico):
        enviados.append(xml_fiscal)
        return SimpleNamespace(elemento=etree.fromstring(_ret()))

    monkeypatch.setattr(eventos_rtc_servico.ClienteSefaz, "chamar", chamar)
    from datetime import datetime

    resultado = await eventos_rtc_servico.registrar(
        sessao_db,
        tenant_id=tenant_rtc.id,
        chave=CHAVE,
        tipo="211122",
        cnpj=CNPJ,
        uf="GO",
        url="https://exemplo.invalido/an",
        ambiente="1",
        certificado=certificado,
        transporte=object(),
        tipo_autor="2",
        creditos_cbs={"1": "5.00"},
        quando=datetime.fromisoformat(DH),
    )
    assert resultado.cstat == "135" and resultado.protocolo == "191270000000001"
    assert b"<cOrgao>91</cOrgao>" in enviados[0]
    assert montar_proc_evento(enviados[0], _ret())
