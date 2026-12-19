"""Regras do Anexo I v1.02 que a DPS confere antes da rede, e as que ficam com a SEFIN.

Fonte: `sources/oficiais/nfse-nacional-v102-2026-12-14/anexo_i-sefin_adn-dps_nfse-snnfse-v1-02-20261210.xlsx`, aba
"RN DPS_NFS-e 1.02" (a linha citada em cada caso é a da planilha). Cada recusa local sai como `ErroRegraDps`, com a
regra e o campo e **sem o valor recusado** (e-mail e documento são dados pessoais).

Decididas aqui (dados da própria entrada): E0010, E0202, E0246 (país ZZ), E0247, E0316, E0318, E0370, E0390,
E0529/E0590 e E0532. Ficam com a SEFIN, com a mensagem oficial e a orientação em `app/nfse/errors.py`: E0025, E0041,
E0116, E0119, E0160, E0190, E0207, E0310 e E0540 (cadastro ou parametrização do Sistema Nacional).
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest
from app.db.models.enums import AmbienteFiscal
from app.nfse import errors as erros_nfse
from app.nfse import servico as emissao_service
from app.nfse.constants import FUSO_BR, SERIE_API_MAX
from app.nfse.dps import (
    SUBITENS_COM_OBRA,
    AtividadeEvento,
    ComercioExterior,
    DpsInput,
    EnderecoExterior,
    ErroRegraDps,
    Ibscbs,
    Prestador,
    Tomador,
    Tributacao,
    dps_para_bytes,
)
from app.nfse.errors import TipoErroFiscal, mensagem_oficial, orientacao
from app.nfse.transport import ResultadoHTTP, erro_http

from tests.test_emissoes_ramos import config_servico, fatura, settings_mock

PRESTADOR = "64339333000122"
#: Um NBS de 9 dígitos que existe na tabela do Anexo B (NBS 2.0) versionada no pacote.
NBS_EXISTENTE = "101011100"


def _entrada(**overrides: Any) -> DpsInput:
    base: dict[str, Any] = dict(
        ambiente=AmbienteFiscal.HOMOLOGACAO,
        c_mun_emissor="5200258",
        serie=1,
        n_dps=1,
        dh_emi=datetime(2026, 11, 28, 9, 0, tzinfo=FUSO_BR),
        prestador=Prestador(documento=PRESTADOR),
        tomador=Tomador(nome="Tomador LTDA", documento="11222333000181"),
        c_trib_nac="010701",
        x_desc_serv="Servico de teste",
        valor=Decimal("10.00"),
    )
    base.update(overrides)
    return DpsInput(**base)


def _recusa(entrada: DpsInput, regra: str, campo: str) -> ErroRegraDps:
    with pytest.raises(ErroRegraDps) as erro:
        dps_para_bytes(entrada)
    assert erro.value.regra == regra, str(erro.value)
    assert erro.value.campo == campo
    assert regra in str(erro.value) and campo in str(erro.value)
    return erro.value


def _exterior(codigo_pais: str = "US") -> EnderecoExterior:
    return EnderecoExterior(
        logradouro="Main Street",
        numero="10",
        bairro="Downtown",
        codigo_pais=codigo_pais,
        codigo_postal="10001",
        cidade="New York",
        estado_provincia="NY",
    )


def _comex() -> ComercioExterior:
    return ComercioExterior(
        md_prestacao="1",
        vinc_prest="0",
        tp_moeda="986",
        mec_af_comex_prestador="01",
        mec_af_comex_tomador="01",
        mov_temp_bens="1",
        mdic="1",
    )


def _ibscbs(c_nbs: str = NBS_EXISTENTE) -> Ibscbs:
    return Ibscbs(c_ind_op="100301", c_class_trib="000001", c_nbs=c_nbs)


class TestE0010Serie:
    """Linha 161, observação: "00001 a 49999 - Emissão com aplicativo próprio"."""

    @pytest.mark.parametrize("serie", [1, SERIE_API_MAX])
    def test_limites_da_faixa_passam(self, serie: int) -> None:
        assert f"<serie>{serie}</serie>".encode() in dps_para_bytes(_entrada(serie=serie))

    @pytest.mark.parametrize("serie", [0, SERIE_API_MAX + 1, 70000])
    def test_fora_da_faixa_recusa(self, serie: int) -> None:
        erro = _recusa(_entrada(serie=serie), "E0010", "serie")
        assert f"série {serie}" not in str(erro), "a mensagem não ecoa o valor recusado"

    def test_limite_e_o_da_fonte(self) -> None:
        assert SERIE_API_MAX == 49_999


class TestE0202TomadorIgualAoPrestador:
    def test_mesmo_cnpj_recusa_sem_ecoar_o_documento(self) -> None:
        erro = _recusa(
            _entrada(tomador=Tomador(nome="Eu mesmo", documento="64.339.333/0001-22")),
            "E0202",
            "tomador.documento",
        )
        assert PRESTADOR not in str(erro)

    def test_cnpj_diferente_passa(self) -> None:
        assert b"<CNPJ>11222333000181</CNPJ>" in dps_para_bytes(_entrada())

    def test_cpf_nao_e_comparado(self) -> None:
        """A regra compara CNPJ; prestador pessoa física com o mesmo CPF não é o caso dela."""
        entrada = _entrada(
            prestador=Prestador(documento="11144477735"),
            tomador=Tomador(nome="Pessoa", documento="11144477735"),
        )
        assert b"<CPF>11144477735</CPF>" in dps_para_bytes(entrada)

    def test_tomador_sem_documento_passa(self) -> None:
        assert b"<toma>" in dps_para_bytes(_entrada(tomador=Tomador(nome="Consumidor")))


class TestE0247Email:
    @pytest.mark.parametrize(
        "email",
        ["sem-arroba.com", "nome@dominio", "@dominio.com", "nome@.com", "a b@c.com", "a@b@c.com"],
    )
    def test_fora_da_estrutura_recusa_sem_ecoar(self, email: str) -> None:
        erro = _recusa(
            _entrada(tomador=Tomador(nome="T", documento="11222333000181", email=email)),
            "E0247",
            "tomador.email",
        )
        assert email not in str(erro)

    @pytest.mark.parametrize("email", ["contato@empresa.com.br", "a@b.co"])
    def test_estrutura_valida_passa(self, email: str) -> None:
        bruto = dps_para_bytes(
            _entrada(tomador=Tomador(nome="T", documento="11222333000181", email=email))
        )
        assert f"<email>{email}</email>".encode() in bruto


class TestE0246PaisDesconhecido:
    def test_zz_no_tomador_recusa(self) -> None:
        _recusa(
            _entrada(
                tomador=Tomador(nome="Estrangeiro", endereco=_exterior("ZZ")),
                comercio_exterior=_comex(),
                ibscbs=_ibscbs(),
            ),
            "E0246",
            "tomador.endereco.codigo_pais",
        )

    def test_pais_existente_passa(self) -> None:
        bruto = dps_para_bytes(
            _entrada(
                tomador=Tomador(nome="Estrangeiro", endereco=_exterior("US")),
                comercio_exterior=_comex(),
                ibscbs=_ibscbs(),
            )
        )
        assert b"<cPais>US</cPais>" in bruto


class TestNbs:
    @pytest.mark.parametrize(
        "c_nbs", ["123456789", "101011199"], ids=["sem-prefixo", "folha-inexistente"]
    )
    def test_e0316_nbs_inexistente_recusa(self, c_nbs: str) -> None:
        """`101011199`: o nível `1.0101` existe na tabela, a folha de 9 dígitos não."""
        erro = _recusa(_entrada(ibscbs=_ibscbs(c_nbs)), "E0316", "ibscbs.c_nbs")
        assert c_nbs not in str(erro)

    def test_nbs_existente_passa(self) -> None:
        assert f"<cNBS>{NBS_EXISTENTE}</cNBS>".encode() in dps_para_bytes(
            _entrada(ibscbs=_ibscbs())
        )

    @pytest.mark.parametrize(
        "exportacao",
        [
            {"tomador": Tomador(nome="Estrangeiro", endereco=_exterior())},
            {"intermediario": Tomador(nome="Intermediario", endereco=_exterior())},
            {"c_pais_prestacao": "US", "c_loc_prestacao": None},
        ],
        ids=["tomador", "intermediario", "pais-da-prestacao"],
    )
    def test_e0318_exportacao_sem_nbs_recusa(self, exportacao: dict[str, Any]) -> None:
        _recusa(_entrada(comercio_exterior=_comex(), **exportacao), "E0318", "ibscbs.c_nbs")

    def test_e0318_nao_vale_quando_o_tomador_emite(self) -> None:
        bruto = dps_para_bytes(_entrada(tp_emit="2", c_pais_prestacao="US"))
        assert b"<cPaisPrestacao>US</cPaisPrestacao>" in bruto


class TestE0532Codigo99:
    @pytest.mark.parametrize("trib_issqn", ["1", "2", "3"])
    def test_codigo_99_sem_nao_incidencia_recusa(self, trib_issqn: str) -> None:
        # Com tribISSQN = 3 o grupo comExt é exigido antes (E0330): ele vai junto para a E0532 ser a recusa.
        _recusa(
            _entrada(
                c_trib_nac="990101",
                tributacao=Tributacao(trib_issqn=trib_issqn),
                comercio_exterior=_comex(),
            ),
            "E0532",
            "tributacao.trib_issqn",
        )

    def test_codigo_99_com_nao_incidencia_passa(self) -> None:
        bruto = dps_para_bytes(_entrada(c_trib_nac="990101", tributacao=Tributacao(trib_issqn="4")))
        assert b"<tribISSQN>4</tribISSQN>" in bruto

    @pytest.mark.parametrize(("c_trib_nac", "esperado"), [("990501", "4"), ("010701", "1")])
    def test_servico_de_emissao_marca_nao_incidencia_no_99(
        self, c_trib_nac: str, esperado: str
    ) -> None:
        """A rota decide `tribISSQN` sozinha: no 99 é 4 (E0532) e sem alíquota (E0602, linha 567)."""
        entrada = emissao_service._montar_entrada(
            invoice=fatura(),
            config=config_servico(
                codigo_tributacao_nacional=c_trib_nac,
                simples_nacional=True,
                extra={"p_tot_trib_sn": "6"},
            ),
            numero_dps=1,
            certificado_cnpj="11222333000181",
            settings=settings_mock(),
        )
        assert entrada.tributacao.trib_issqn == esperado
        assert (entrada.tributacao.p_aliq is None) is (esperado == "4")


class TestE0529E0590Exportacao:
    def test_exportacao_com_prestacao_no_brasil_recusa(self) -> None:
        _recusa(
            _entrada(
                tomador=Tomador(nome="Estrangeiro", endereco=_exterior()),
                tributacao=Tributacao(trib_issqn="3"),
                comercio_exterior=_comex(),
                ibscbs=_ibscbs(),
            ),
            "E0529/E0590",
            "tributacao.trib_issqn",
        )

    def test_exportacao_com_prestacao_no_exterior_passa(self) -> None:
        bruto = dps_para_bytes(
            _entrada(
                c_pais_prestacao="US",
                tributacao=Tributacao(trib_issqn="3"),
                comercio_exterior=_comex(),
                ibscbs=_ibscbs(),
            )
        )
        assert b"<tribISSQN>3</tribISSQN>" in bruto

    def test_tomador_emitente_nao_e_cenario_da_e0529(self) -> None:
        bruto = dps_para_bytes(_entrada(tp_emit="2", tributacao=Tributacao(trib_issqn="3")))
        assert b"<tribISSQN>3</tribISSQN>" in bruto


class TestE0370Obra:
    @pytest.mark.parametrize("c_trib_nac", sorted(SUBITENS_COM_OBRA))
    def test_subitem_de_obra_recusa(self, c_trib_nac: str) -> None:
        _recusa(_entrada(c_trib_nac=c_trib_nac), "E0370", "c_trib_nac")

    def test_lista_e_a_da_regra(self) -> None:
        assert len(SUBITENS_COM_OBRA) == 13
        assert {"070501", "141403"} <= SUBITENS_COM_OBRA

    def test_vizinho_fora_da_lista_passa(self) -> None:
        assert b"<cTribNac>070301</cTribNac>" in dps_para_bytes(_entrada(c_trib_nac="070301"))


class TestE0390AtividadeEvento:
    @pytest.mark.parametrize("c_trib_nac", ["120101", "121301", "171001"])
    def test_item_12_ou_17_10_sem_atv_evento_recusa(self, c_trib_nac: str) -> None:
        _recusa(_entrada(c_trib_nac=c_trib_nac), "E0390", "atv_evento")

    def test_com_atv_evento_passa(self) -> None:
        evento = AtividadeEvento(
            nome="Show", dt_ini=date(2026, 12, 1), dt_fim=date(2026, 12, 2), id_atv_evt="EVT1"
        )
        entrada = _entrada(
            c_trib_nac="121301",
            atv_evento=evento,
            ambiente=AmbienteFiscal.PRODUCAO,
            dh_emi=datetime(2026, 12, 14, 9, 0, tzinfo=FUSO_BR),
            ibscbs=_ibscbs(),
        )
        assert b"<atvEvento>" in dps_para_bytes(entrada)

    def test_item_17_fora_do_10_passa(self) -> None:
        assert b"<cTribNac>170101</cTribNac>" in dps_para_bytes(_entrada(c_trib_nac="170101"))


#: Regras que dependem de cadastro ou parametrização do Sistema Nacional: não se decidem localmente.
REMOTAS = ("E0025", "E0041", "E0116", "E0119", "E0160", "E0190", "E0207", "E0310", "E0540")


class TestRegrasRemotas:
    @pytest.mark.parametrize("codigo", REMOTAS)
    def test_catalogo_tem_mensagem_oficial_e_orientacao(self, codigo: str) -> None:
        assert mensagem_oficial(codigo)
        dica = orientacao(codigo)
        assert dica is not None
        assert any(caractere in dica for caractere in "áéíóúãõç")

    def test_codigo_desconhecido_nao_tem_mensagem(self) -> None:
        assert mensagem_oficial(None) is None
        assert mensagem_oficial("E9999") is None
        assert mensagem_oficial(" e0025 ") == mensagem_oficial("E0025")

    @pytest.mark.parametrize("codigo", REMOTAS)
    def test_recusa_da_sefin_volta_classificada_com_o_codigo(self, codigo: str) -> None:
        texto = mensagem_oficial(codigo)
        corpo = {"erros": [{"codigo": codigo, "descricao": texto}]}
        resultado = ResultadoHTTP(
            status_code=400, json=corpo, texto=json.dumps(corpo), duracao_ms=1.0
        )
        erro = erro_http(resultado, "a SEFIN recusou a DPS", ambiente="2")

        assert erro.tipo is TipoErroFiscal.REJEICAO
        assert erro.transitorio is False
        assert erro.codigos == [codigo]
        assert erro.mensagens[0].descricao == texto

    def test_remotas_nao_tem_conferencia_local(self) -> None:
        """Mesmo dado que a SEFIN recusaria por cadastro sai da montagem: quem decide é ela."""
        assert dps_para_bytes(_entrada(c_trib_nac="010701"))
        assert set(REMOTAS) <= set(erros_nfse.REGRAS_REMOTAS)
