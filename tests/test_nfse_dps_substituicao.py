"""Grupo `subst` da DPS (substituição de NFS-e) e competência fixa, nos leiautes 1.01 e 1.02.

Fonte: `TCSubstituicao` e `TSCodJustSubst` de `tiposComplexos_v1.0x.xsd`/`tiposSimples_v1.0x.xsd` (versionados em
`src/notasbr/schemas/nfse-1.01` e `nfse-1.02`); regra E0078 (cMotivo 99 exige xMotivo) do Anexo I v1.02
(`F-NFSE-ANEXO-I-V1.02-20261210`, aba "RN DPS_NFS-e 1.02", linha 205). Validação local contra o XSD, sem rede.
"""

from __future__ import annotations

from datetime import date

import pytest
from app.nfse.constants import NS_NFSE, VersaoLeiaute
from app.nfse.dps import ErroDps, Substituicao, dps_para_bytes
from lxml import etree

from tests.test_nfse_leiaute_102 import CHAVE_101, CHAVE_102, _entrada, _erros, schemas_dps  # noqa: F401

N = f"{{{NS_NFSE}}}"
MOTIVO = "Valor do servico informado errado na nota anterior"


def _dps(versao: VersaoLeiaute, **extra: object) -> bytes:
    return dps_para_bytes(_entrada(versao_leiaute=versao, **extra))


class TestGrupoSubst:
    @pytest.mark.parametrize(
        ("versao", "chave"),
        [
            (VersaoLeiaute.V1_01, CHAVE_101),
            (VersaoLeiaute.V1_02, CHAVE_102),
            # A chave do 1.01 (só dígitos) cabe no padrão do 1.02: uma DPS 1.02 substitui nota do 1.01.
            (VersaoLeiaute.V1_02, CHAVE_101),
        ],
    )
    def test_dps_com_subst_valida_no_xsd(self, schemas_dps, versao, chave) -> None:  # noqa: F811
        xml = _dps(
            versao,
            substituicao=Substituicao(chave=chave, c_motivo="99", x_motivo=MOTIVO),
            d_compet=date(2026, 11, 30),
        )

        assert _erros(schemas_dps[versao], xml) == []
        inf = etree.fromstring(xml).find(f"{N}infDPS")
        assert inf.findtext(f"{N}subst/{N}chSubstda") == chave
        assert inf.findtext(f"{N}subst/{N}cMotivo") == "99"
        assert inf.findtext(f"{N}subst/{N}xMotivo") == MOTIVO
        assert inf.findtext(f"{N}dCompet") == "2026-11-30"
        nomes = [etree.QName(filho).localname for filho in inf]
        assert nomes.index("subst") == nomes.index("cLocEmi") + 1
        assert nomes.index("prest") == nomes.index("subst") + 1

    def test_sem_xmotivo_o_grupo_sai_so_com_chave_e_codigo(self, schemas_dps) -> None:  # noqa: F811
        xml = _dps(VersaoLeiaute.V1_02, substituicao=Substituicao(chave=CHAVE_102, c_motivo="01"))

        assert _erros(schemas_dps[VersaoLeiaute.V1_02], xml) == []
        grupo = etree.fromstring(xml).find(f"{N}infDPS/{N}subst")
        assert [etree.QName(filho).localname for filho in grupo] == ["chSubstda", "cMotivo"]

    def test_sem_substituicao_nao_ha_grupo_e_a_competencia_e_a_data_de_emissao(self) -> None:
        inf = etree.fromstring(_dps(VersaoLeiaute.V1_02)).find(f"{N}infDPS")

        assert inf.find(f"{N}subst") is None
        assert inf.findtext(f"{N}dCompet") == inf.findtext(f"{N}dhEmi")[:10]


class TestRecusaLocal:
    def test_chave_102_nao_cabe_na_dps_101(self) -> None:
        with pytest.raises(ErroDps, match="chSubstda fora do padrão"):
            _dps(
                VersaoLeiaute.V1_01,
                substituicao=Substituicao(chave=CHAVE_102, c_motivo="01"),
            )

    @pytest.mark.parametrize("codigo", ["1", "06", "00", "9"])
    def test_motivo_fora_do_dominio(self, codigo: str) -> None:
        with pytest.raises(ErroDps, match="cMotivo da substituição inválido"):
            _dps(VersaoLeiaute.V1_02, substituicao=Substituicao(chave=CHAVE_102, c_motivo=codigo))

    def test_motivo_99_exige_descricao(self) -> None:
        with pytest.raises(ErroDps, match="E0078"):
            _dps(VersaoLeiaute.V1_02, substituicao=Substituicao(chave=CHAVE_102, c_motivo="99"))

    @pytest.mark.parametrize("descricao", ["curto demais", "x" * 256, " " * 20])
    def test_descricao_fora_do_tamanho(self, descricao: str) -> None:
        with pytest.raises(ErroDps, match="15 a 255"):
            _dps(
                VersaoLeiaute.V1_02,
                substituicao=Substituicao(chave=CHAVE_102, c_motivo="05", x_motivo=descricao),
            )
