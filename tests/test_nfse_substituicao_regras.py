"""Regras E0059 a E0064 do Anexo I v1.02 (`F-NFSE-ANEXO-I-V1.02-20261210`, aba "RN DPS_NFS-e 1.02", linhas 189 a 194).

O que a substituta não pode mudar depende do regime da nota antiga (`opSimpNac` na DPS dela) e do regime da
substituta: a competência nunca muda (conferida à parte); não optante na substituta fixa o código do serviço e o local
da prestação (e o código municipal, salvo vindo de MEI, E0062); Simples na substituta fixa o tomador identificado e o
valor do serviço.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.nfse import substituicao
from app.nfse.constants import FUSO_BR
from app.nfse.dps import Tomador
from app.nfse.substituicao import (
    NotaOriginal,
    SubstituicaoRecusada,
    conferir_campos_fixos,
    tomador_da_dps,
)

from tests.apoio_evento_nfse import MOTIVOS_SEM_PROVA, evento_xml, sem_prova

CNPJ_TOMADOR = "11222333000181"


def _nota(op_simp_nac: str | None) -> NotaOriginal:
    return NotaOriginal(
        c_loc_emi="5200258",
        tp_emit="1",
        emitente="11222333000181",
        op_simp_nac=op_simp_nac,
        tomador=CNPJ_TOMADOR,
        v_serv=Decimal("10.00"),
        c_trib_nac="010701",
        c_trib_mun="001",
        c_loc_prestacao="5200258",
        d_compet=date(2026, 12, 1),
        gerada_em=datetime(2026, 12, 1, tzinfo=UTC),
    )


IGUAL = {
    "tomador": CNPJ_TOMADOR,
    "valor": Decimal("10.00"),
    "c_trib_nac": "010701",
    "c_trib_mun": "001",
    "c_loc_prestacao": "5200258",
}
TUDO_DIFERENTE = {
    "tomador": "11144477735",
    "valor": Decimal("11.00"),
    "c_trib_nac": "010702",
    "c_trib_mun": "002",
    "c_loc_prestacao": "3550308",
}


@pytest.mark.parametrize(
    ("antes", "depois", "regra", "fixos"),
    [
        ("1", "1", "E0059", ["cTribNac", "cTribMun", "cLocPrestacao"]),
        ("1", "2", "E0060", ["tomador", "vServ"]),
        ("1", "3", "E0060", ["tomador", "vServ"]),
        ("2", "2", "E0061", ["tomador", "vServ"]),
        ("2", "3", "E0061", ["tomador", "vServ"]),
        ("2", "1", "E0062", ["cTribNac", "cLocPrestacao"]),
        ("3", "3", "E0063", ["tomador", "vServ"]),
        ("3", "2", "E0063", ["tomador", "vServ"]),
        ("3", "1", "E0064", ["cTribNac", "cTribMun", "cLocPrestacao"]),
    ],
)
def test_cada_combinacao_de_regime_fixa_os_campos_da_regra(antes, depois, regra, fixos) -> None:
    with pytest.raises(SubstituicaoRecusada) as erro:
        conferir_campos_fixos(_nota(antes), op_simp_nac=depois, **TUDO_DIFERENTE)

    mensagem = str(erro.value)
    assert mensagem.startswith(f"{regra}:")
    assert f"alterar {', '.join(fixos)} " in mensagem
    # Com os campos fixos iguais, o resto pode mudar.
    livres = {**TUDO_DIFERENTE, **{k: v for k, v in IGUAL.items() if _campo(k) in fixos}}
    conferir_campos_fixos(_nota(antes), op_simp_nac=depois, **livres)


def _campo(parametro: str) -> str:
    return {
        "tomador": "tomador",
        "valor": "vServ",
        "c_trib_nac": "cTribNac",
        "c_trib_mun": "cTribMun",
        "c_loc_prestacao": "cLocPrestacao",
    }[parametro]


def test_tomador_compara_o_documento_sem_mascara() -> None:
    conferir_campos_fixos(_nota("3"), op_simp_nac="3", **{**IGUAL, "tomador": "11.222.333/0001-81"})


def test_nota_antiga_sem_tomador_identificado_nao_fixa_o_tomador() -> None:
    sem_tomador = replace(_nota("3"), tomador=None)

    conferir_campos_fixos(sem_tomador, op_simp_nac="3", **{**IGUAL, "tomador": "11144477735"})


def test_regime_da_nota_antiga_desconhecido_fica_com_a_sefin() -> None:
    conferir_campos_fixos(_nota(None), op_simp_nac="1", **TUDO_DIFERENTE)


def test_relogio_da_substituicao_e_o_de_brasilia() -> None:
    agora = substituicao._agora()

    assert agora.tzinfo is FUSO_BR


class TestDubleDaSefin:
    """O dublê faz o que o Sistema Nacional faz na substituição, para os testes de fluxo valerem alguma coisa."""

    def _dps(self, n_dps: int, chave: str) -> bytes:
        from app.nfse.constants import VersaoLeiaute
        from app.nfse.dps import Substituicao, dps_para_bytes

        from tests.test_nfse_leiaute_102 import _entrada

        return dps_para_bytes(
            _entrada(
                n_dps=n_dps,
                versao_leiaute=VersaoLeiaute.V1_01,
                substituicao=Substituicao(chave=chave, c_motivo="01"),
            )
        )

    def test_registra_o_105102_e_recusa_substituir_de_novo(self) -> None:
        from app.nfse.adapter import SefinMockAdapter
        from app.nfse.errors import ErroSefin

        from tests.test_nfse_leiaute_102 import CHAVE_101

        sefin = SefinMockAdapter()
        substituta = sefin.emitir(self._dps(2, CHAVE_101))

        evento = sefin.consultar_evento(CHAVE_101, "105102", 1)
        assert evento is not None
        assert substituta.chave_acesso.encode() in evento
        assert b"<xMotivo>" not in evento
        with pytest.raises(ErroSefin) as recusa:
            sefin.emitir(self._dps(3, CHAVE_101))
        assert recusa.value.mensagens[0].codigo == "E0046"

    def test_dps_ilegivel_nao_tem_substituicao(self) -> None:
        from app.nfse.adapter import _substituicao_da_dps

        assert _substituicao_da_dps(b"<DPS") is None


class TestDesfechoDaTroca:
    ANTIGA, NOVA = "1" * 50, "2" * 50

    def _nfse(self, chave: str, subst: str | None = None, dps: bool = True) -> bytes:
        grupo = f"<subst><chSubstda>{subst}</chSubstda></subst>" if subst else ""
        corpo = f"<DPS><infDPS>{grupo}</infDPS></DPS>" if dps else ""
        return (
            f'<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse"><infNFSe Id="NFS{chave}">{corpo}'
            "</infNFSe></NFSe>"
        ).encode()

    def _evento(self, antiga: str, substituta: str) -> bytes:
        return evento_xml(antiga, "105102", grupo=f"<chSubstituta>{substituta}</chSubstituta>")

    def _desfecho(self, nfse: bytes, evento: bytes | None) -> bool | None:
        return substituicao.desfecho_da_troca(
            nfse, evento, chave_antiga=self.ANTIGA, chave_substituta=self.NOVA, ambiente="2"
        )

    def test_chave_na_substituta_prova_a_troca(self) -> None:
        assert self._desfecho(self._nfse(self.NOVA, self.ANTIGA), None) is True

    def test_evento_desta_troca_prova_a_troca(self) -> None:
        assert self._desfecho(b"<NFSe", self._evento(self.ANTIGA, self.NOVA)) is True

    def test_negativa_exige_nfse_valida_sem_subst_e_evento_ausente(self) -> None:
        assert self._desfecho(self._nfse(self.NOVA), None) is False

    @pytest.mark.parametrize(
        ("nfse", "evento"),
        [
            (b"<NFSe", None),
            (b"", None),
            ("outra-chave", None),
            ("sem-dps", None),
            ("subst-de-outra", None),
            ("valida", b"<evento"),
            ("valida", "evento-de-outra-troca"),
            ("valida", "evento-de-outra-nota"),
            *(("valida", f"sem-prova:{motivo}") for motivo in MOTIVOS_SEM_PROVA),
        ],
    )
    def test_o_que_nao_prova_e_inconclusivo(self, nfse, evento) -> None:
        nfses = {
            "outra-chave": self._nfse("3" * 50),
            "sem-dps": self._nfse(self.NOVA, dps=False),
            "subst-de-outra": self._nfse(self.NOVA, "4" * 50),
            "valida": self._nfse(self.NOVA),
        }
        eventos = {
            "evento-de-outra-troca": self._evento(self.ANTIGA, "5" * 50),
            "evento-de-outra-nota": self._evento("6" * 50, self.NOVA),
            **{
                f"sem-prova:{motivo}": xml
                for motivo, xml in sem_prova(
                    self.ANTIGA, "105102", f"<chSubstituta>{self.NOVA}</chSubstituta>"
                ).items()
            },
        }
        assert self._desfecho(nfses.get(nfse, nfse), eventos.get(evento, evento)) is None


@pytest.mark.parametrize(
    ("tomador", "esperado"),
    [
        (None, None),
        (Tomador(nome="Ana", documento="11144477735"), "11144477735"),
        (Tomador(nome="John", nif="US123"), "US123"),
        (Tomador(nome="Ana", documento="11144477735", nif="US123"), "11144477735"),
        (Tomador(nome="Sem documento"), None),
    ],
)
def test_e0063_compara_o_tomador_como_a_dps_o_identifica(
    tomador: Tomador | None, esperado: str | None
) -> None:
    """E0060, E0061 e E0063 (linhas 190, 191 e 193): CPF, CNPJ ou NIF, o que a DPS levar."""
    assert tomador_da_dps(SimpleNamespace(tomador=tomador)) == esperado
