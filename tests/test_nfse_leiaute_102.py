"""Leiaute 1.02 da NFS-e nacional (NT 009 v1.02, Releases 1 a 3) e a transição do 1.01 (ADR 0017).

Cada bloco prova uma regra que falha se for removida:

- fontes: os cinco arquivos de 14/12/2026 são os bytes do manifesto, e `nfse-1.02/` é o ZIP oficial byte a byte;
- perfis: os padrões de chave, de referência a evento, o limite de `gAjusteBCLocImoveis` e a ordem de
  `gDesconto` são **lidos do XSD** de cada versão e comparados com o código;
- versão por envio: regra de emissão, registro de endpoints, cliente que recusa documento de outra versão;
- DPS: 1.02 valida no `DPS_v1.02.xsd` e é recusada pelo 1.01 (e vice-versa); os grupos da NT 009 validam nos
  dois XSD; as recusas locais citam o item da NT;
- eventos: cancelamento e os 16 tipos no `pedRegEvento_v1.02.xsd` com a chave nova (série + alfanumérico);
- leitura: chave decomposta, `emitRepres` e conferência da série;
- serviço: emissão em produção sai 1.02, o evento `autorizada` registra a leitura, cancelamento e eventos seguem
  a versão da nota.

Nenhuma chamada sai da máquina: transporte `httpx.MockTransport` e dublê da SEFIN.
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml
from app.certificates.cofre import CertificadoA1
from app.core.config import Settings
from app.core.schemas import raiz_schemas
from app.db.models.enums import AmbienteFiscal
from app.nfse import constants, dps
from app.nfse.adapter import SefinMockAdapter, SefinNacionalClient, _chave_simulada
from app.nfse.constants import FUSO_BR, LeiauteIndisponivel, VersaoLeiaute, enderecos
from app.nfse.documento_autorizado import DocumentoAutorizado
from app.nfse.dps import (
    AjusteBC,
    AjusteLocacaoImovel,
    AtividadeEvento,
    BemMovel,
    CobrancaCondominio,
    Condominios,
    DescontoCondominio,
    DetalheCobrancaCondominio,
    DfeNacional,
    DocFiscalOutro,
    DocOutro,
    DocumentoAjusteBC,
    DpsInput,
    Endereco,
    EnderecoExterior,
    EnderecoExteriorSimples,
    EnderecoImovel,
    EnderecoSimples,
    ErroDps,
    Ibscbs,
    Imovel,
    LocacaoImovel,
    Prestador,
    Tomador,
    Tributacao,
    UnidadeImobiliaria,
    dps_para_bytes,
)
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.evento import (
    ErroDeEvento,
    PedidoCancelamento,
    assinar_pedido_evento,
    construir_pedido_evento,
    id_evento_registrado,
    id_pedido_evento,
)
from app.nfse.evento_em_voo import conferir_prova
from app.nfse.eventos_tipos import (
    RESTRICOES,
    TIPOS_EVENTO,
    ErroDeEventoCatalogo,
    construir_evento,
    obter_tipo,
    validar_campo,
)
from app.nfse.leiaute import (
    INICIO_V2_PRODUCAO,
    PERFIS,
    perfil,
    versao_do_xml,
    versao_para_emissao,
)
from app.nfse.leitura import (
    ChaveInvalida,
    EmitenteRepresentado,
    NfseLida,
    conferir_serie_na_chave,
    decompor_chave,
    ler_nfse,
)
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx

RAIZ = Path(__file__).resolve().parent.parent
PASTA_FONTES = RAIZ / "sources" / "oficiais" / "nfse-nacional-v102-2026-12-14"
ZIP_XSD = PASTA_FONTES / "esquemas-xsd-v1.02-20261208.zip"
XS = "{http://www.w3.org/2001/XMLSchema}"

#: Chave 1.02 (item 2.17): cMun + ambGer + tpInsc + CNPJ + nNFSe + AnoMes + série 00001 + código A1B2 + DV.
CHAVE_102 = (
    "3550308" + "2" + "2" + "11222333000181" + "0000000000001" + "2612" + "00001" + "A1B2" + "7"
)
#: Chave do 1.01 (50 dígitos no padrão `[0-9]{6}[0-9A-Z]{14}[0-9]{30}`).
CHAVE_101 = "355030" + "11222333000181" + "9" * 30
#: `TSIdNumEvento` 1.02: as 49 primeiras posições da chave nova + 7 dígitos.
ID_EVENTO_102 = CHAVE_102[:49] + "7101201"
CNPJ = "11222333000181"
DH = "2026-12-14T12:00:00+00:00"
MOTIVO = "Descricao do evento com mais de quinze caracteres"
PRODUCAO_DEZEMBRO = datetime(2026, 12, 14, 10, 0, tzinfo=FUSO_BR)


def _schema(versao: VersaoLeiaute, raiz: str) -> etree.XMLSchema:
    regra = perfil(versao)
    caminho = raiz_schemas() / regra.pasta_schemas / regra.xsd(raiz)
    return etree.XMLSchema(etree.parse(str(caminho)))


@pytest.fixture(scope="module")
def schemas_dps() -> dict[VersaoLeiaute, etree.XMLSchema]:
    return {v: _schema(v, "DPS") for v in VersaoLeiaute}


@pytest.fixture(scope="module")
def schemas_evento() -> dict[VersaoLeiaute, etree.XMLSchema]:
    return {v: _schema(v, "pedRegEvento") for v in VersaoLeiaute}


def _erros(schema: etree.XMLSchema, xml: bytes) -> list[str]:
    schema.validate(etree.fromstring(xml))
    return [f"linha {e.line}: {e.message}" for e in list(schema.error_log)[:5]]


def _entrada(**extra: object) -> DpsInput:
    base: dict[str, object] = {
        "ambiente": AmbienteFiscal.PRODUCAO,
        "c_mun_emissor": "3550308",
        "serie": 1,
        "n_dps": 1,
        "dh_emi": PRODUCAO_DEZEMBRO,
        "prestador": Prestador(documento=CNPJ),
        "tomador": Tomador(nome="Tomador de Teste", documento="11144477735"),
        "c_trib_nac": "010701",
        "x_desc_serv": "Servico de teste",
        "valor": Decimal("10.00"),
        "ibscbs": Ibscbs(c_ind_op="100301", c_class_trib="000001", c_nbs="101011100"),
    }
    base.update(extra)
    if str(base["c_trib_nac"]).startswith("99") and "tributacao" not in extra:
        # E0532 (Anexo I v1.02, linha 528): o serviço 99.XX.XX é sempre não incidência (tribISSQN = 4).
        base["tributacao"] = Tributacao(trib_issqn="4")
    return DpsInput(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Fontes
# ---------------------------------------------------------------------------
FONTES = {
    "F-NFSE-NT009-V1.02": "nt-009-se-cgnfse-v1-02.pdf",
    "F-NFSE-XSD-V1.02-20261208": "esquemas-xsd-v1.02-20261208.zip",
    "F-NFSE-ANEXO-I-V1.02-20261210": "anexo_i-sefin_adn-dps_nfse-snnfse-v1-02-20261210.xlsx",
    "F-NFSE-ANEXO-II-V1.02-20261208": "anexo-ii-sefin-adn-pedregevt-evt-snnfse-v1.02-20261208.xlsx",
    "F-NFSE-NT008-V1.03": "nt-008-se-cgnfse-danfse-v1-03.pdf",
    "F-NFSE-NT008-V1.03.01": "nt-008-se-cgnfse-danfse-20261215-v-1-03-01.pdf",
}


@pytest.fixture(scope="module")
def manifesto() -> dict[str, dict[str, object]]:
    dados = yaml.safe_load((RAIZ / "sources" / "manifest.yaml").read_text(encoding="utf-8"))
    return {f["id"]: f for f in dados["fontes"]}


class TestFontes:
    @pytest.mark.parametrize(("identificador", "nome"), sorted(FONTES.items()))
    def test_arquivo_e_o_do_manifesto(
        self, manifesto: dict[str, dict[str, object]], identificador: str, nome: str
    ) -> None:
        entrada = manifesto[identificador]
        caminho = PASTA_FONTES / nome
        conteudo = caminho.read_bytes()
        assert entrada["arquivo"] == caminho.relative_to(RAIZ).as_posix()
        assert entrada["sha256"] == hashlib.sha256(conteudo).hexdigest()
        assert entrada["bytes"] == len(conteudo)
        assert entrada["data_acesso"] == (
            "2026-12-27" if identificador == "F-NFSE-NT008-V1.03.01" else "2026-12-14"
        )
        assert str(entrada["url_pagina"]).startswith(
            "https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/"
        )

    def test_xsd_versionados_sao_o_zip_oficial_byte_a_byte(self) -> None:
        pasta = raiz_schemas() / "nfse-1.02"
        with zipfile.ZipFile(ZIP_XSD) as pacote:
            oficiais = {
                Path(n).name: pacote.read(n) for n in pacote.namelist() if n.endswith(".xsd")
            }
        locais = {p.name: p.read_bytes() for p in pasta.glob("*.xsd")}
        assert len(oficiais) == 10
        assert locais == oficiais


# ---------------------------------------------------------------------------
# Perfis lidos do XSD
# ---------------------------------------------------------------------------
def _simples(versao: VersaoLeiaute) -> dict[str, etree._Element]:
    regra = perfil(versao)
    arvore = etree.parse(
        str(raiz_schemas() / regra.pasta_schemas / f"tiposSimples_v{versao.value}.xsd")
    )
    return {t.get("name"): t for t in arvore.iter(f"{XS}simpleType") if t.get("name")}


def _complexos(versao: VersaoLeiaute) -> dict[str, etree._Element]:
    regra = perfil(versao)
    arvore = etree.parse(
        str(raiz_schemas() / regra.pasta_schemas / f"tiposComplexos_v{versao.value}.xsd")
    )
    return {t.get("name"): t for t in arvore.iter(f"{XS}complexType") if t.get("name")}


class TestPerfisSaoOsDoXsd:
    @pytest.mark.parametrize("versao", list(VersaoLeiaute))
    def test_padrao_da_chave(self, versao: VersaoLeiaute) -> None:
        padrao = _simples(versao)["TSChaveNFSe"].find(f".//{XS}pattern").get("value")
        assert PERFIS[versao].padrao_chave == padrao

    @pytest.mark.parametrize("versao", list(VersaoLeiaute))
    def test_padrao_da_referencia_a_evento(self, versao: VersaoLeiaute) -> None:
        padrao = _simples(versao)["TSIdNumEvento"].find(f".//{XS}pattern").get("value")
        assert PERFIS[versao].padrao_id_num_evento == padrao

    @pytest.mark.parametrize("versao", list(VersaoLeiaute))
    def test_versao_aceita_pelo_tsver(self, versao: VersaoLeiaute) -> None:
        padrao = _simples(versao)["TVerNFSe"].find(f".//{XS}pattern").get("value")
        assert versao.value.replace(".", "\\.") in padrao.split("|")
        outra = next(v for v in VersaoLeiaute if v is not versao)
        assert outra.value.replace(".", "\\.") not in padrao.split("|")

    @pytest.mark.parametrize("versao", list(VersaoLeiaute))
    def test_limite_de_ajustes_por_unidade(self, versao: VersaoLeiaute) -> None:
        tipo = _complexos(versao)["TCRTCUnidadesImobiliarias"]
        elemento = next(
            e for e in tipo.iter(f"{XS}element") if e.get("name") == "gAjusteBCLocImoveis"
        )
        assert PERFIS[versao].max_ajustes_loc_imoveis == int(elemento.get("maxOccurs"))

    @pytest.mark.parametrize("versao", list(VersaoLeiaute))
    def test_ordem_do_desconto_condominial(self, versao: VersaoLeiaute) -> None:
        tipo = _complexos(versao)["TCRTCDescontoCondominio"]
        ordem = tuple(e.get("name") for e in tipo.iter(f"{XS}element"))
        assert PERFIS[versao].ordem_desconto_condominio == ordem

    def test_versao_desconhecida_e_recusada(self) -> None:
        with pytest.raises(ValueError):
            perfil("1.03")

    def test_tipo_sem_pattern_no_xsd_e_erro(self, monkeypatch, tmp_path) -> None:
        from app.nfse import leiaute

        pasta = tmp_path / "nfse-9.9"
        pasta.mkdir()
        (pasta / "tiposSimples_v9.9.xsd").write_text(
            '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>', encoding="utf-8"
        )
        monkeypatch.setattr(leiaute, "raiz_schemas", lambda: tmp_path)
        with pytest.raises(LookupError, match="TSChaveNFSe"):
            leiaute._padrao_do_xsd("nfse-9.9", "9.9", "TSChaveNFSe")

    @pytest.mark.parametrize(
        "chave",
        [
            # Chave da fixture sintética do leiaute anterior (valida no NFSe_v1.01.xsd oficial).
            "35503082114447770001610000000000000000000000000007",
            # CNPJ alfanumérico nas posições da inscrição (10 a 23): o TSChaveNFSe 1.01 publicado recusa.
            "355030822" + "12ABC34501DE35" + "0" * 27,
            # Letra nas posições 7 a 9 (cMun/ambGer/tpInsc): o padrão 1.01 publicado aceita.
            "355030ABC" + "11222333000181" + "0" * 27,
            CHAVE_102,
        ],
    )
    def test_chave_101_concorda_com_o_xsd_publicado(self, chave: str) -> None:
        """O motor segue o `TSChaveNFSe` do XSD 1.01, inclusive onde ele destoa da composição da chave."""
        tipos = (raiz_schemas() / "nfse-1.01" / "tiposSimples_v1.01.xsd").as_uri()
        schema = etree.XMLSchema(
            etree.XML(
                '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" '
                'xmlns="http://www.sped.fazenda.gov.br/nfse" '
                'targetNamespace="http://www.sped.fazenda.gov.br/nfse" elementFormDefault="qualified">'
                f'<xs:include schemaLocation="{tipos}"/><xs:element name="c" type="TSChaveNFSe"/>'
                "</xs:schema>"
            )
        )
        documento = etree.XML(f'<c xmlns="http://www.sped.fazenda.gov.br/nfse">{chave}</c>')
        assert perfil(VersaoLeiaute.V1_01).chave_valida(chave) is schema.validate(documento)


# ---------------------------------------------------------------------------
# Versão por envio e endpoints
# ---------------------------------------------------------------------------
class TestVersaoParaEmissao:
    @pytest.mark.parametrize("preferencia", ["1.01", "1.02", None])
    @pytest.mark.parametrize("quando", [PRODUCAO_DEZEMBRO, datetime(2026, 12, 1, tzinfo=FUSO_BR)])
    def test_homologacao_e_sempre_102(self, quando: datetime, preferencia: str | None) -> None:
        """A preferência é só da produção, e a data da virada também."""
        assert (
            versao_para_emissao(
                AmbienteFiscal.HOMOLOGACAO, quando, preferencia_producao=preferencia
            )
            is VersaoLeiaute.V1_02
        )

    def test_producao_antes_do_v2_e_101(self) -> None:
        antes = datetime(2026, 12, 8, 19, 59, tzinfo=FUSO_BR)
        assert versao_para_emissao(AmbienteFiscal.PRODUCAO, antes) is VersaoLeiaute.V1_01

    def test_producao_a_partir_do_v2_e_102(self) -> None:
        assert (
            versao_para_emissao(AmbienteFiscal.PRODUCAO, INICIO_V2_PRODUCAO) is VersaoLeiaute.V1_02
        )

    def test_data_sem_fuso_vale_como_brasilia(self) -> None:
        assert (
            versao_para_emissao(AmbienteFiscal.PRODUCAO, datetime(2026, 12, 8, 20, 0))
            is VersaoLeiaute.V1_02
        )

    def test_sem_data_usa_agora(self) -> None:
        assert versao_para_emissao(AmbienteFiscal.PRODUCAO) is VersaoLeiaute.V1_02

    def test_preferencia_101_explicita(self) -> None:
        assert (
            versao_para_emissao(
                AmbienteFiscal.PRODUCAO, PRODUCAO_DEZEMBRO, preferencia_producao="1.01"
            )
            is VersaoLeiaute.V1_01
        )

    def test_preferencia_invalida_e_recusada(self) -> None:
        with pytest.raises(ValueError):
            versao_para_emissao(
                AmbienteFiscal.PRODUCAO, PRODUCAO_DEZEMBRO, preferencia_producao="1.03"
            )

    def test_sem_preferencia_le_a_configuracao(self, monkeypatch, schemas_dps) -> None:
        """Fonte única: `NFSE_VERSAO_LEIAUTE_PRODUCAO=1.01` chega à DPS montada sem versão fixada."""
        monkeypatch.setattr(
            "app.core.config.get_settings",
            lambda: Settings(environment="test", nfse_versao_leiaute_producao="1.01"),
        )
        assert (
            versao_para_emissao(AmbienteFiscal.PRODUCAO, PRODUCAO_DEZEMBRO) is VersaoLeiaute.V1_01
        )
        xml = dps_para_bytes(_entrada())
        assert b'versao="1.01"' in xml
        assert _erros(schemas_dps[VersaoLeiaute.V1_01], xml) == []

    def test_configuracao_so_aceita_as_duas_versoes(self) -> None:
        assert Settings(environment="test").nfse_versao_leiaute_producao == "1.02"
        with pytest.raises(ValueError):
            Settings(environment="test", nfse_versao_leiaute_producao="1.03")  # type: ignore[arg-type]


class TestVersaoDoXml:
    @pytest.mark.parametrize("vazio", [None, b"", ""])
    def test_sem_documento_e_101(self, vazio: bytes | str | None) -> None:
        assert versao_do_xml(vazio) is VersaoLeiaute.V1_01

    def test_sem_atributo_e_101(self) -> None:
        assert versao_do_xml(b"<DPS/>") is VersaoLeiaute.V1_01

    def test_le_bytes_e_texto(self) -> None:
        assert versao_do_xml(b'<?xml version="1.0"?><DPS versao="1.02"/>') is VersaoLeiaute.V1_02
        assert versao_do_xml("<NFSe versao='1.01'/>") is VersaoLeiaute.V1_01

    def test_versao_desconhecida_e_erro(self) -> None:
        with pytest.raises(ValueError):
            versao_do_xml(b'<DPS versao="1.03"/>')

    @pytest.mark.parametrize(
        "xml",
        [
            b'<!-- versao="1.02" --><DPS/>',
            b'<?xml version="1.0"?><?nota versao="1.02"?><DPS versao="1.01"/>',
            b'<DPS><infDPS versao="1.02"/></DPS>',
        ],
    )
    def test_so_o_atributo_da_raiz_conta(self, xml: bytes) -> None:
        """Comentário, instrução de processamento e nó interno com `versao=` não decidem a versão."""
        assert versao_do_xml(xml) is VersaoLeiaute.V1_01

    def test_xml_ilegivel_e_erro(self) -> None:
        with pytest.raises(ValueError, match="ilegível"):
            versao_do_xml(b'<DPS versao="1.02"')


class TestRegistroDeEndpoints:
    def test_producao_102_e_o_ambiente_2(self) -> None:
        registro = enderecos(AmbienteFiscal.PRODUCAO, VersaoLeiaute.V1_02)
        assert registro.sefin == "https://sefin.nfse.gov.br/v2"
        assert registro.adn == "https://adn.nfse.gov.br"
        assert registro.prefixo_adn_contribuintes == "/v2"
        assert registro.pendencia and "Swagger" in registro.pendencia
        dados = yaml.safe_load((RAIZ / "sources" / "manifest.yaml").read_text(encoding="utf-8"))
        fonte = next(f for f in dados["fontes"] if f["id"] == registro.fonte)
        assert (RAIZ / fonte["arquivo"]).is_file()

    @pytest.mark.parametrize(
        ("ambiente", "versao"),
        [
            (AmbienteFiscal.PRODUCAO, VersaoLeiaute.V1_01),
            (AmbienteFiscal.HOMOLOGACAO, VersaoLeiaute.V1_02),
        ],
    )
    def test_endpoints_antigos(self, ambiente: AmbienteFiscal, versao: VersaoLeiaute) -> None:
        """O 1.01 de produção e a Produção Restrita, que recebe o 1.02 no endereço de sempre."""
        registro = enderecos(ambiente, versao)
        assert registro.sefin.endswith("/SefinNacional")
        assert registro.prefixo_adn_contribuintes == "/contribuintes"
        assert registro.pendencia is None
        assert constants.sefin_url(ambiente, versao) == registro.sefin
        assert constants.adn_url(ambiente, versao) == registro.adn

    def test_homologacao_101_nao_tem_endpoint(self) -> None:
        with pytest.raises(LeiauteIndisponivel, match="não há endpoint cadastrado"):
            enderecos(AmbienteFiscal.HOMOLOGACAO, VersaoLeiaute.V1_01)

    def test_url_por_versao(self) -> None:
        assert constants.sefin_url(AmbienteFiscal.PRODUCAO, VersaoLeiaute.V1_02) == (
            "https://sefin.nfse.gov.br/v2"
        )
        assert constants.adn_url(AmbienteFiscal.PRODUCAO, VersaoLeiaute.V1_02) == (
            "https://adn.nfse.gov.br"
        )


# ---------------------------------------------------------------------------
# Cliente HTTP (transporte falso)
# ---------------------------------------------------------------------------
def _cliente_falso(
    versao: VersaoLeiaute, capturadas: list[httpx.Request], resposta: dict[str, object]
) -> SefinNacionalClient:
    def handler(requisicao: httpx.Request) -> httpx.Response:
        capturadas.append(requisicao)
        return httpx.Response(200, json=resposta)

    return SefinNacionalClient(
        AmbienteFiscal.PRODUCAO, transport=httpx.MockTransport(handler), versao_leiaute=versao
    )


class TestClientePorVersao:
    def test_102_vai_aos_endpoints_v2(self) -> None:
        from app.nfse.transport import gzip_b64

        capturadas: list[httpx.Request] = []
        nfse = b'<NFSe versao="1.02"><infNFSe Id="NFS' + CHAVE_102.encode() + b'"/></NFSe>'
        cliente = _cliente_falso(
            VersaoLeiaute.V1_02,
            capturadas,
            {
                "chaveAcesso": CHAVE_102,
                "nfseXmlGZipB64": gzip_b64(nfse),
                "eventoXmlGZipB64": gzip_b64(b"<evento/>"),
                "StatusProcessamento": "NENHUM_DOCUMENTO_LOCALIZADO",
            },
        )
        cliente.emitir(b'<DPS versao="1.02"/>')
        cliente.registrar_evento(CHAVE_102, b'<pedRegEvento versao="1.02"/>')
        cliente.distribuicao_dfe(1)
        cliente.eventos_nfse(CHAVE_102)
        urls = [str(r.url).split("?")[0] for r in capturadas]
        assert urls == [
            "https://sefin.nfse.gov.br/v2/nfse",
            f"https://sefin.nfse.gov.br/v2/nfse/{CHAVE_102}/eventos",
            "https://adn.nfse.gov.br/v2/DFe/1",
            f"https://adn.nfse.gov.br/v2/NFSe/{CHAVE_102}/Eventos",
        ]
        assert "1.02" in repr(cliente)

    def test_101_segue_nos_endpoints_antigos(self) -> None:
        capturadas: list[httpx.Request] = []
        cliente = _cliente_falso(
            VersaoLeiaute.V1_01, capturadas, {"StatusProcessamento": "NENHUM_DOCUMENTO_LOCALIZADO"}
        )
        cliente.distribuicao_dfe(1)
        assert str(capturadas[0].url).startswith("https://adn.nfse.gov.br/contribuintes/DFe/1")

    @pytest.mark.parametrize(
        ("versao", "documento"),
        [
            (VersaoLeiaute.V1_01, b'<DPS versao="1.02"/>'),
            (VersaoLeiaute.V1_02, b'<DPS versao="1.01"/>'),
            (VersaoLeiaute.V1_02, b"<DPS/>"),
        ],
    )
    def test_documento_de_outra_versao_nao_sai(
        self, versao: VersaoLeiaute, documento: bytes
    ) -> None:
        capturadas: list[httpx.Request] = []
        cliente = _cliente_falso(versao, capturadas, {})
        with pytest.raises(ErroSefin) as emissao:
            cliente.emitir(documento)
        with pytest.raises(ErroSefin):
            cliente.registrar_evento(CHAVE_102, documento.replace(b"DPS", b"pedRegEvento"))
        assert emissao.value.tipo is TipoErroFiscal.VALIDACAO_LOCAL
        assert capturadas == []

    def test_homologacao_101_recusada_na_construcao(self) -> None:
        with pytest.raises(LeiauteIndisponivel):
            SefinNacionalClient(AmbienteFiscal.HOMOLOGACAO, versao_leiaute=VersaoLeiaute.V1_01)


# ---------------------------------------------------------------------------
# DPS 1.02 x XSD
# ---------------------------------------------------------------------------
class TestDpsPorVersao:
    def test_producao_em_dezembro_sai_102_e_valida(self, schemas_dps) -> None:
        xml = dps_para_bytes(_entrada())
        assert b'versao="1.02"' in xml
        assert _erros(schemas_dps[VersaoLeiaute.V1_02], xml) == []
        # O XSD 1.01 recusa a mesma DPS só pela versão: prova de que os dois não se misturam.
        assert _erros(schemas_dps[VersaoLeiaute.V1_01], xml) != []

    def test_versao_fixada_vale_sobre_a_regra(self, schemas_dps) -> None:
        xml = dps_para_bytes(_entrada(versao_leiaute=VersaoLeiaute.V1_01))
        assert b'versao="1.01"' in xml
        assert _erros(schemas_dps[VersaoLeiaute.V1_01], xml) == []
        assert _erros(schemas_dps[VersaoLeiaute.V1_02], xml) != []

    def test_homologacao_sai_102(self, schemas_dps) -> None:
        xml = dps_para_bytes(_entrada(ambiente=AmbienteFiscal.HOMOLOGACAO))
        assert b'versao="1.02"' in xml
        assert _erros(schemas_dps[VersaoLeiaute.V1_02], xml) == []

    def test_dps_102_assinada_valida(self, schemas_dps) -> None:
        from app.certificates.cofre import CertificadoA1
        from app.nfse.signer import assinar_dps

        from tests.test_fase2_certificado import SENHA, gerar_pfx

        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
        assinada = assinar_dps(dps_para_bytes(_entrada()), certificado)
        assert _erros(schemas_dps[VersaoLeiaute.V1_02], assinada) == []

    @pytest.mark.parametrize("versao", list(VersaoLeiaute))
    def test_tomador_e_destinatario_com_endereco_e_email(self, schemas_dps, versao) -> None:
        """Item 2.10: endereço do tomador e do destinatário vai antes de `email`, na ordem do XSD."""
        endereco = Endereco(
            logradouro="Rua A",
            numero="1",
            bairro="Centro",
            codigo_municipio="3550308",
            uf="SP",
            cep="01001000",
        )
        tomador = Tomador(
            nome="Tomador", documento="11144477735", email="t@exemplo.com.br", endereco=endereco
        )
        destino = Tomador(
            nome="D" * 200,
            documento="11222333000181",
            email="d@exemplo.com.br",
            endereco=EnderecoExterior(
                logradouro="Main",
                numero="2",
                bairro="Down",
                codigo_pais="US",
                codigo_postal="10001",
                cidade="NY",
                estado_provincia="NY",
            ),
        )
        ibs = Ibscbs(
            c_ind_op="100301",
            c_class_trib="000001",
            c_nbs="101011100",
            ind_dest="1",
            destinatario=destino,
        )
        xml = dps_para_bytes(_entrada(tomador=tomador, ibscbs=ibs, versao_leiaute=versao))
        assert _erros(schemas_dps[versao], xml) == []


def _completa(versao: VersaoLeiaute, **extra: object) -> DpsInput:
    """DPS do subitem 99.05 com todos os grupos da NT 009 que a biblioteca monta."""
    imovel = Imovel(
        c_mun="3550308",
        locacao=LocacaoImovel(
            p_copropriedade=Decimal("100"),
            v_tot_oper=Decimal("300.00"),
            v_desc_incond_tot=Decimal("5"),
            v_desc_cond_tot=Decimal("1"),
            d_venc_orig=date(2026, 12, 20),
        ),
        unidades=[
            UnidadeImobiliaria(
                c_cib="ABC1234X",
                insc_imob_fisc="123",
                ajustes=[
                    AjusteLocacaoImovel("01", Decimal("10")),
                    AjusteLocacaoImovel("99", Decimal("2"), "Outra"),
                ],
            ),
            UnidadeImobiliaria(
                endereco=EnderecoImovel(
                    cep="01001-000", logradouro="Rua B", numero="5", complemento="ap 1", bairro="Sé"
                )
            ),
        ],
    )
    condominios = Condominios(
        d_venc_orig=date(2026, 12, 10),
        cobrancas=[
            CobrancaCondominio(
                "01",
                Decimal("250.00"),
                "Ordinario",
                detalhes=[DetalheCobrancaCondominio("007", Decimal("50.00"), "Energia")],
            ),
            CobrancaCondominio("05", Decimal("50.00")),
        ],
        descontos=[
            DescontoCondominio("1", "Pontualidade", Decimal("10.00")),
            DescontoCondominio("2", "Antecipado", Decimal("5.00")),
        ],
    )
    ajuste = AjusteBC(
        v_ajuste_issqn=Decimal("1.00"),
        documentos=[
            DocumentoAjusteBC(
                tp_ajuste="101",
                v_tot_doc=Decimal("10"),
                v_ajuste_aplic=Decimal("5"),
                dfe_nacional=DfeNacional("1", CHAVE_102),
                dt_emi_doc=date(2026, 12, 1),
                dt_comp_doc=date(2026, 12, 1),
                fornecedor=Tomador(nome="Fornecedor", documento="11144477735"),
            ),
            DocumentoAjusteBC(
                tp_ajuste="99",
                x_tp_ajuste="Outra deducao",
                v_tot_doc=Decimal("10"),
                v_ajuste_aplic=Decimal("10"),
                doc_fiscal_outro=DocFiscalOutro("3550308", "123", "Nota municipal"),
            ),
            DocumentoAjusteBC(
                tp_ajuste="2",
                v_tot_doc=Decimal("3"),
                v_ajuste_aplic=Decimal("1"),
                doc_outro=DocOutro("7", "Recibo"),
            ),
        ],
        v_ajuste_ibscbs_comext=Decimal("-2.50"),
    )
    base: dict[str, object] = {
        "c_trib_nac": "990501",
        "valor": Decimal("300.00"),
        "v_desc_incond": Decimal("10.00"),
        "v_desc_cond": Decimal("5.00"),
        "ajuste_bc": ajuste,
        "versao_leiaute": versao,
        "ibscbs": Ibscbs(
            c_ind_op="100301",
            c_class_trib="000001",
            c_nbs="101011100",
            imovel=imovel,
            bens_moveis=[BemMovel("84713012", "Notebook", 2)],
            condominios=condominios,
        ),
    }
    base.update(extra)
    return _entrada(**base)


@pytest.fixture
def so_estrutura(monkeypatch) -> None:
    """Combinações que as regras do Anexo I não deixam juntas numa nota só: aqui se prova a estrutura contra o XSD."""
    monkeypatch.setattr(dps, "_validar_conteudo", lambda _entrada: None)


@pytest.mark.usefixtures("so_estrutura")
class TestGruposDaNt009:
    @pytest.mark.parametrize("versao", list(VersaoLeiaute))
    def test_dps_completa_valida_no_xsd_da_versao(self, schemas_dps, versao) -> None:
        xml = dps_para_bytes(_completa(versao))
        assert _erros(schemas_dps[versao], xml) == []
        for trecho in (b"<vAjusteBC>", b"<imovel>", b"<bensMoveis>", b"<condominios>"):
            assert trecho in xml
        assert b"<vAjusteBCIBSCBSComExt>-2.50</vAjusteBCIBSCBSComExt>" in xml

    def test_ajuste_so_percentual_valida(self, schemas_dps) -> None:
        xml = dps_para_bytes(_entrada(ajuste_bc=AjusteBC(p_ajuste_issqn=Decimal("12.5"))))
        assert b"<vAjusteBC><pAjusteBCISSQN>12.50</pAjusteBCISSQN></vAjusteBC>" in xml
        assert _erros(schemas_dps[VersaoLeiaute.V1_02], xml) == []

    def test_ordem_do_desconto_muda_no_102(self) -> None:
        """Item 2.19: `xTpDesconto` antes de `vDesconto` no 1.02; o contrário no 1.01."""
        novo = dps_para_bytes(_completa(VersaoLeiaute.V1_02))
        antigo = dps_para_bytes(_completa(VersaoLeiaute.V1_01))
        assert novo.index(b"<xTpDesconto>") < novo.index(b"<vDesconto>")
        assert antigo.index(b"<vDesconto>") < antigo.index(b"<xTpDesconto>")

    @pytest.mark.parametrize("versao", list(VersaoLeiaute))
    def test_evento_com_municipio_identificador_e_endereco(self, schemas_dps, versao) -> None:
        for evento in (
            AtividadeEvento(
                "Show", date(2026, 12, 20), date(2026, 12, 21), c_mun="3304557", id_atv_evt="EVT1"
            ),
            AtividadeEvento(
                "Feira",
                date(2026, 12, 20),
                date(2026, 12, 20),
                endereco=EnderecoSimples(
                    "Rua C", "9", "Centro", cep="01001000", complemento="galpao"
                ),
            ),
            AtividadeEvento(
                "Congresso",
                date(2026, 12, 20),
                date(2026, 12, 22),
                endereco=EnderecoSimples(
                    "Main", "1", "Down", exterior=EnderecoExteriorSimples("10001", "NY", "NY")
                ),
            ),
        ):
            xml = dps_para_bytes(
                _entrada(c_trib_nac="121301", atv_evento=evento, versao_leiaute=versao)
            )
            assert _erros(schemas_dps[versao], xml) == []

    def test_limite_de_ajustes_e_da_versao(self, schemas_dps) -> None:
        ajustes = [AjusteLocacaoImovel("01", Decimal("1")) for _ in range(11)]
        imovel = Imovel(
            c_mun="3550308", unidades=[UnidadeImobiliaria(c_cib="ABC1234X", ajustes=ajustes)]
        )
        ibs = Ibscbs(c_ind_op="100301", c_class_trib="000001", c_nbs="101011100", imovel=imovel)
        antigo = dps_para_bytes(
            _entrada(c_trib_nac="990301", ibscbs=ibs, versao_leiaute=VersaoLeiaute.V1_01)
        )
        assert _erros(schemas_dps[VersaoLeiaute.V1_01], antigo) == []
        with pytest.raises(ErroDps, match="até 10 ocorrências"):
            dps_para_bytes(
                _entrada(c_trib_nac="990301", ibscbs=ibs, versao_leiaute=VersaoLeiaute.V1_02)
            )

    def test_grupos_recusados_no_leiaute_anterior(self) -> None:
        antes = datetime(2026, 11, 20, 10, 0, tzinfo=FUSO_BR)
        with pytest.raises(ErroDps, match="grupos da NT 009"):
            dps_para_bytes(_entrada(dh_emi=antes, ajuste_bc=AjusteBC(v_ajuste_issqn=Decimal("1"))))


def _doc(**campos: object) -> DocumentoAjusteBC:
    base: dict[str, object] = {
        "tp_ajuste": "2",
        "v_tot_doc": Decimal("10"),
        "v_ajuste_aplic": Decimal("5"),
        "doc_outro": DocOutro("1", "Recibo"),
    }
    base.update(campos)
    return DocumentoAjusteBC(**base)  # type: ignore[arg-type]


def _com_ibs(**campos: object) -> Ibscbs:
    return Ibscbs(c_ind_op="100301", c_class_trib="000001", c_nbs="101011100", **campos)  # type: ignore[arg-type]


def _evento(**campos: object) -> AtividadeEvento:
    base: dict[str, object] = {
        "nome": "Show",
        "dt_ini": date(2026, 12, 20),
        "dt_fim": date(2026, 12, 21),
        "id_atv_evt": "E1",
    }
    base.update(campos)
    return AtividadeEvento(**base)  # type: ignore[arg-type]


_IMOVEL = Imovel(c_mun="3550308")
_COND = Condominios(date(2026, 12, 10), [CobrancaCondominio("01", Decimal("300.00"))])

RECUSAS: list[tuple[str, dict[str, object], str]] = [
    (
        "ajuste p e v",
        {"ajuste_bc": AjusteBC(p_ajuste_issqn=Decimal(1), v_ajuste_issqn=Decimal(1))},
        "não ambos",
    ),
    ("percentual > 100", {"ajuste_bc": AjusteBC(p_ajuste_issqn=Decimal(101))}, "até 100"),
    ("percentual negativo", {"ajuste_bc": AjusteBC(p_ajuste_issqn=Decimal(-1))}, "negativo"),
    ("valor negativo", {"ajuste_bc": AjusteBC(v_ajuste_issqn=Decimal(-1))}, "negativo"),
    ("comext não numérico", {"ajuste_bc": AjusteBC(v_ajuste_ibscbs_comext="x")}, "numérico"),  # type: ignore[arg-type]
    ("documentos demais", {"ajuste_bc": AjusteBC(documentos=[_doc()] * 1001)}, "até 1000"),
    (
        "tipo descontinuado",
        {"ajuste_bc": AjusteBC(documentos=[_doc(tp_ajuste="1")])},
        "descontinuados",
    ),
    ("sem total", {"ajuste_bc": AjusteBC(documentos=[_doc(v_tot_doc=None)])}, "exige vTotDoc"),
    (
        "aplicado > total",
        {"ajuste_bc": AjusteBC(documentos=[_doc(v_ajuste_aplic=Decimal(11))])},
        "menor ou igual",
    ),
    ("sem origem", {"ajuste_bc": AjusteBC(documentos=[_doc(doc_outro=None)])}, "exatamente um"),
    (
        "duas origens",
        {
            "ajuste_bc": AjusteBC(
                documentos=[_doc(doc_fiscal_outro=DocFiscalOutro("3550308", "1", "x"))]
            )
        },
        "exatamente um",
    ),
    (
        "tipo de chave",
        {
            "ajuste_bc": AjusteBC(
                documentos=[_doc(doc_outro=None, dfe_nacional=DfeNacional("4", "1"))]
            )
        },
        "tipoChaveDFe",
    ),
    (
        "município do documento",
        {
            "ajuste_bc": AjusteBC(
                documentos=[_doc(doc_outro=None, doc_fiscal_outro=DocFiscalOutro("35", "1", "x"))]
            )
        },
        "cMunDocFiscal",
    ),
    (
        "fornecedor sem documento",
        {"ajuste_bc": AjusteBC(documentos=[_doc(fornecedor=Tomador(nome="F"))])},
        "fornec exige",
    ),
    (
        "fornecedor com CEP errado",
        {
            "ajuste_bc": AjusteBC(
                documentos=[
                    _doc(
                        fornecedor=Tomador(
                            nome="F",
                            documento="11144477735",
                            endereco=Endereco("R", "1", "B", "3550308", "SP", "123"),
                        )
                    )
                ]
            )
        },
        "CEP do fornecedor",
    ),
    ("evento sem nome", {"atv_evento": _evento(nome=" ")}, "xNome"),
    ("evento invertido", {"atv_evento": _evento(dt_fim=date(2026, 12, 1))}, "dtFim"),
    ("evento sem local", {"atv_evento": _evento(id_atv_evt=None)}, "idAtvEvt ou end"),
    ("evento cMun curto", {"atv_evento": _evento(c_mun="33")}, "atvEvento/cMun inválido"),
    ("evento cMun fora do subitem", {"atv_evento": _evento(c_mun="3304557")}, "12.13 e 17.10"),
    (
        "evento sem CEP nem exterior",
        {"atv_evento": _evento(id_atv_evt=None, endereco=EnderecoSimples("R", "1", "B"))},
        "CEP ou endereço",
    ),
    (
        "evento CEP curto",
        {
            "atv_evento": _evento(
                id_atv_evt=None, endereco=EnderecoSimples("R", "1", "B", cep="123")
            )
        },
        "CEP do evento",
    ),
    ("imovel cMun", {"ibscbs": _com_ibs(imovel=Imovel(c_mun="1"))}, "imovel/cMun"),
    (
        "copropriedade zero",
        {"ibscbs": _com_ibs(imovel=Imovel("3550308", LocacaoImovel(Decimal(0), Decimal(1))))},
        "pCopropriedade",
    ),
    (
        "copropriedade acima",
        {"ibscbs": _com_ibs(imovel=Imovel("3550308", LocacaoImovel(Decimal(101), Decimal(1))))},
        "pCopropriedade",
    ),
    (
        "total da locação negativo",
        {"ibscbs": _com_ibs(imovel=Imovel("3550308", LocacaoImovel(Decimal(50), Decimal(-1))))},
        "vTotOper",
    ),
    (
        "unidades demais",
        {
            "ibscbs": _com_ibs(
                imovel=Imovel("3550308", unidades=[UnidadeImobiliaria(c_cib="12345678")] * 100)
            )
        },
        "até 99",
    ),
    (
        "unidade sem CIB nem endereço",
        {"ibscbs": _com_ibs(imovel=Imovel("3550308", unidades=[UnidadeImobiliaria()]))},
        "cCIB ou end",
    ),
    (
        "CIB curto",
        {"ibscbs": _com_ibs(imovel=Imovel("3550308", unidades=[UnidadeImobiliaria(c_cib="123")]))},
        "8 caracteres",
    ),
    (
        "CEP do imóvel",
        {
            "ibscbs": _com_ibs(
                imovel=Imovel(
                    "3550308", unidades=[UnidadeImobiliaria(endereco=EnderecoImovel("1", "R", "1"))]
                )
            )
        },
        "CEP do imóvel",
    ),
    (
        "tipo de ajuste do imóvel",
        {
            "ibscbs": _com_ibs(
                imovel=Imovel(
                    "3550308",
                    unidades=[
                        UnidadeImobiliaria(
                            c_cib="12345678", ajustes=[AjusteLocacaoImovel("05", Decimal(1))]
                        )
                    ],
                )
            )
        },
        "tpAjusteBCLocImoveis",
    ),
    (
        "bens demais",
        {"ibscbs": _com_ibs(bens_moveis=[BemMovel("84713012", "x", 1)] * 1001)},
        "até 1000",
    ),
    ("NCM", {"ibscbs": _com_ibs(bens_moveis=[BemMovel("8471", "x", 1)])}, "cNCMBemMovel"),
    (
        "descrição do bem",
        {"ibscbs": _com_ibs(bens_moveis=[BemMovel("84713012", " ", 1)])},
        "xNCMBemMovel",
    ),
    (
        "quantidade",
        {"ibscbs": _com_ibs(bens_moveis=[BemMovel("84713012", "x", 0)])},
        "qtdNCMBemMovel",
    ),
    (
        "quantidade fracionária",
        {"ibscbs": _com_ibs(bens_moveis=[BemMovel("84713012", "x", 1.9)])},  # type: ignore[arg-type]
        "inteiro",
    ),
    (
        "quantidade decimal",
        {"ibscbs": _com_ibs(bens_moveis=[BemMovel("84713012", "x", Decimal(2))])},  # type: ignore[arg-type]
        "inteiro",
    ),
    (
        "quantidade booleana",
        {"ibscbs": _com_ibs(bens_moveis=[BemMovel("84713012", "x", True)])},
        "inteiro",
    ),
    (
        "condominio fora do 99.05",
        {"ibscbs": _com_ibs(imovel=_IMOVEL, condominios=_COND)},
        "exclusivo",
    ),
    (
        "condominio sem imovel",
        {"c_trib_nac": "990501", "ibscbs": _com_ibs(condominios=_COND)},
        "exige o grupo imovel",
    ),
    (
        "sem cobrança",
        {
            "c_trib_nac": "990501",
            "ibscbs": _com_ibs(imovel=_IMOVEL, condominios=Condominios(date(2026, 12, 1), [])),
        },
        "de 1 a 20",
    ),
    (
        "descontos demais",
        {
            "c_trib_nac": "990501",
            "ibscbs": _com_ibs(
                imovel=_IMOVEL,
                condominios=Condominios(
                    date(2026, 12, 1),
                    _COND.cobrancas,
                    [DescontoCondominio("1", "x", Decimal(0))] * 11,
                ),
            ),
        },
        "até 10 gDesconto",
    ),
    (
        "tipo de cobrança",
        {
            "c_trib_nac": "990501",
            "ibscbs": _com_ibs(
                imovel=_IMOVEL,
                condominios=Condominios(date(2026, 12, 1), [CobrancaCondominio("06", Decimal(1))]),
            ),
        },
        "tpCobranca",
    ),
    (
        "detalhes demais",
        {
            "c_trib_nac": "990501",
            "ibscbs": _com_ibs(
                imovel=_IMOVEL,
                condominios=Condominios(
                    date(2026, 12, 1),
                    [
                        CobrancaCondominio(
                            "01",
                            Decimal(1),
                            detalhes=[DetalheCobrancaCondominio("001", Decimal(0))] * 21,
                        )
                    ],
                ),
            ),
        },
        "até 20 gDetCobranca",
    ),
    (
        "tipo de detalhe",
        {
            "c_trib_nac": "990501",
            "ibscbs": _com_ibs(
                imovel=_IMOVEL,
                condominios=Condominios(
                    date(2026, 12, 1),
                    [
                        CobrancaCondominio(
                            "01",
                            Decimal(1),
                            detalhes=[DetalheCobrancaCondominio("037", Decimal(0))],
                        )
                    ],
                ),
            ),
        },
        "tpDetCobranca",
    ),
    (
        "tipo de desconto",
        {
            "c_trib_nac": "990501",
            "ibscbs": _com_ibs(
                imovel=_IMOVEL,
                condominios=Condominios(
                    date(2026, 12, 1), _COND.cobrancas, [DescontoCondominio("3", "x", Decimal(0))]
                ),
            ),
        },
        "tpDesconto",
    ),
    (
        "desconto sem descrição",
        {
            "c_trib_nac": "990501",
            "ibscbs": _com_ibs(
                imovel=_IMOVEL,
                condominios=Condominios(
                    date(2026, 12, 1), _COND.cobrancas, [DescontoCondominio("1", " ", Decimal(0))]
                ),
            ),
        },
        "xTpDesconto",
    ),
    (
        "vServ diferente da soma",
        {
            "c_trib_nac": "990501",
            "valor": Decimal("299.99"),
            "ibscbs": _com_ibs(imovel=_IMOVEL, condominios=_COND),
        },
        "soma de vCobranca",
    ),
    (
        "desconto incondicionado diferente",
        {
            "c_trib_nac": "990501",
            "valor": Decimal("300.00"),
            "v_desc_incond": Decimal("1.00"),
            "ibscbs": _com_ibs(imovel=_IMOVEL, condominios=_COND),
        },
        "vDescIncond",
    ),
    (
        "desconto condicionado diferente",
        {
            "c_trib_nac": "990501",
            "valor": Decimal("300.00"),
            "v_desc_cond": Decimal("1.00"),
            "ibscbs": _com_ibs(imovel=_IMOVEL, condominios=_COND),
        },
        "vDescCond",
    ),
    (
        "destinatário sem nome",
        {"ibscbs": _com_ibs(destinatario=Tomador(nome=" ", documento="11144477735"))},
        "nome do destinatário",
    ),
]


@pytest.mark.parametrize(("caso", "campos", "mensagem"), RECUSAS, ids=[r[0] for r in RECUSAS])
def test_recusas_locais_dos_grupos(caso: str, campos: dict[str, object], mensagem: str) -> None:
    with pytest.raises(ErroDps, match=mensagem):
        dps_para_bytes(_entrada(**campos))


def _condominio(valor: str, cobrancas: list[str], **campos: object) -> DpsInput:
    cobrancas_dps = [CobrancaCondominio("01", Decimal(c)) for c in cobrancas]
    descontos = [DescontoCondominio("1", "Pontualidade", Decimal("0.005"))] * 2
    return _entrada(
        c_trib_nac="990501",
        valor=Decimal(valor),
        ibscbs=_com_ibs(
            imovel=_IMOVEL, condominios=Condominios(date(2026, 12, 10), cobrancas_dps, descontos)
        ),
        **campos,
    )


def test_total_do_condominio_confere_com_os_valores_que_vao_no_xml() -> None:
    """Cada valor sai no XML com 2 casas: a conferência soma o que foi escrito, não o que foi informado."""
    xml = dps_para_bytes(
        _condominio("20.02", ["10.005", "10.005"], v_desc_incond=Decimal("0.02"))
    ).decode()
    assert "<vServ>20.02</vServ>" in xml
    assert xml.count("<vCobranca>10.01</vCobranca>") == 2
    assert "<vDescIncond>0.02</vDescIncond>" in xml
    assert xml.count("<vDesconto>0.01</vDesconto>") == 2

    # Iguais como informados, diferentes no XML: 10.01 contra 10.00 e 20.01 contra 2 x 10.01.
    for valor, cobrancas in (("10.005", ["10.00"]), ("20.01", ["10.005", "10.005"])):
        with pytest.raises(ErroDps, match="soma de vCobranca"):
            dps_para_bytes(_condominio(valor, cobrancas, v_desc_incond=Decimal("0.02")))
    with pytest.raises(ErroDps, match="vDescIncond"):
        dps_para_bytes(_condominio("10.00", ["10.00"], v_desc_incond=Decimal("0.01")))


# ---------------------------------------------------------------------------
# Eventos
# ---------------------------------------------------------------------------
class TestEventos102:
    def test_cancelamento_102_com_chave_nova_valida(self, schemas_evento) -> None:
        pedido = PedidoCancelamento(
            chave=CHAVE_102,
            cnpj_autor=CNPJ,
            c_motivo="1",
            x_motivo=MOTIVO,
            ambiente="1",
            dh_evento=PRODUCAO_DEZEMBRO,
            versao=VersaoLeiaute.V1_02,
        )
        xml = construir_pedido_evento(pedido)
        assert b'versao="1.02"' in xml
        assert f'Id="PRE{CHAVE_102}101101"'.encode() in xml
        assert _erros(schemas_evento[VersaoLeiaute.V1_02], xml) == []
        assert _erros(schemas_evento[VersaoLeiaute.V1_01], xml) != []

    def test_chave_nova_recusada_no_101(self) -> None:
        with pytest.raises(ErroDeEvento, match=r"1\.01"):
            id_pedido_evento(CHAVE_102, "101101", versao=VersaoLeiaute.V1_01)
        assert id_pedido_evento(CHAVE_102, "101101", VersaoLeiaute.V1_02) == f"PRE{CHAVE_102}101101"

    def test_id_do_evento_registrado_102(self) -> None:
        assert id_evento_registrado(CHAVE_102, "101101", 2, VersaoLeiaute.V1_02) == (
            f"EVT{CHAVE_102}101101002"
        )

    def test_chave_antiga_vale_no_102(self) -> None:
        """Nota 1.01 tem chave só de dígitos, que o padrão 1.02 também aceita."""
        assert perfil(VersaoLeiaute.V1_02).chave_valida("3550308" + "2" * 43)

    @pytest.mark.parametrize("codigo", sorted(TIPOS_EVENTO))
    def test_os_16_tipos_validam_no_102(self, schemas_evento, codigo: str) -> None:
        exemplo = {
            "TSMotivo": MOTIVO,
            "TSCPF": "11144477735",
            "TSChaveNFSe": CHAVE_102,
            "TSNumProcAdmAnaliseFiscalCanc": "123456",
            "TSIdNumEvento": ID_EVENTO_102,
        }
        campos = {}
        for definicao in obter_tipo(codigo).campos:
            if definicao.tipo in exemplo:
                campos[definicao.nome] = exemplo[definicao.tipo]
            elif definicao.tipo.startswith("TSCod"):
                campos[definicao.nome] = str(RESTRICOES[definicao.tipo]["enum"][0])
        xml = construir_evento(
            codigo,
            chave=CHAVE_102,
            cnpj_autor=CNPJ,
            campos=campos,
            ambiente="1",
            dh_evento=DH,
            versao=VersaoLeiaute.V1_02,
        )
        assert _erros(schemas_evento[VersaoLeiaute.V1_02], xml) == []

    def test_evento_generico_recusa_chave_nova_no_101(self) -> None:
        with pytest.raises(ErroDeEventoCatalogo, match=r"1\.01"):
            construir_evento(
                "202201",
                chave=CHAVE_102,
                cnpj_autor=CNPJ,
                campos={},
                ambiente="1",
                dh_evento=DH,
                versao=VersaoLeiaute.V1_01,
            )

    def test_referencia_a_evento_segue_a_versao(self) -> None:
        validar_campo("idEvManifRej", "TSIdNumEvento", ID_EVENTO_102, VersaoLeiaute.V1_02)
        with pytest.raises(ErroDeEventoCatalogo, match="padrão"):
            validar_campo(
                "idEvManifRej", "TSIdNumEvento", ID_EVENTO_102, versao=VersaoLeiaute.V1_01
            )


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------
def _nfse(versao: str = "1.02", chave: str = CHAVE_102, extra: str = "", serie: str = "1") -> bytes:
    return (
        f'<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse" versao="{versao}">'
        f'<infNFSe Id="NFS{chave}"><verCalcIBSCBS>calc-1.2</verCalcIBSCBS>{extra}'
        f"<DPS><infDPS><serie>{serie}</serie></infDPS></DPS></infNFSe></NFSe>"
    ).encode()


class TestLeitura:
    def test_decompoe_chave_102(self) -> None:
        partes = decompor_chave(CHAVE_102, VersaoLeiaute.V1_02)
        assert (partes.c_mun, partes.amb_ger, partes.tp_insc, partes.inscricao) == (
            "3550308",
            "2",
            "2",
            CNPJ,
        )
        assert (partes.n_nfse, partes.ano_mes, partes.serie_dps, partes.codigo, partes.dv) == (
            "0000000000001",
            "2612",
            "00001",
            "A1B2",
            "7",
        )

    def test_decompoe_chave_101(self) -> None:
        partes = decompor_chave(CHAVE_101, VersaoLeiaute.V1_01)
        assert partes.serie_dps is None and len(partes.codigo) == 9

    def test_chave_fora_do_padrao(self) -> None:
        with pytest.raises(ChaveInvalida):
            decompor_chave(CHAVE_102, VersaoLeiaute.V1_01)

    @pytest.mark.parametrize(("tag", "documento"), [("CNPJ", CNPJ), ("CPF", "11144477735")])
    def test_le_representacao(self, tag: str, documento: str) -> None:
        extra = f"<emitRepres><indRepresentacao>3</indRepresentacao><{tag}>{documento}</{tag}></emitRepres>"
        lida = ler_nfse(_nfse(extra=extra))
        assert lida.emit_repres == EmitenteRepresentado("3", documento)
        assert lida.emit_repres.descricao == "Emissão por Procurador"
        assert lida.como_dict()["emit_repres"]["documento"] == documento
        assert lida.ver_calc_ibscbs == "calc-1.2"
        assert conferir_serie_na_chave(lida) is True

    def test_indicador_fora_do_xsd(self) -> None:
        assert "fora do XSD" in EmitenteRepresentado("7", CNPJ).descricao

    def test_sem_representacao_e_sem_id(self) -> None:
        lida = ler_nfse(b'<NFSe versao="1.02"><infNFSe/></NFSe>')
        assert lida.chave is None and lida.emit_repres is None
        assert lida.como_dict()["emit_repres"] is None
        assert ler_nfse(b"<NFSe/>").chave is None

    def test_conferencia_da_serie(self) -> None:
        assert conferir_serie_na_chave(ler_nfse(_nfse(serie="2"))) is False
        assert conferir_serie_na_chave(ler_nfse(_nfse(versao="1.01", chave=CHAVE_101))) is None
        assert conferir_serie_na_chave(ler_nfse(_nfse(serie=""))) is None
        invalida = NfseLida(VersaoLeiaute.V1_02, "x" * 50, "1", None, None)
        assert conferir_serie_na_chave(invalida) is False


# ---------------------------------------------------------------------------
# Dublê
# ---------------------------------------------------------------------------
class TestDuble:
    def test_chave_102_leva_a_serie_e_codigo_alfanumerico(self) -> None:
        adapter = SefinMockAdapter(AmbienteFiscal.PRODUCAO, representacao=("3", CNPJ))
        resposta = adapter.emitir(dps_para_bytes(_entrada(serie=7)))
        partes = decompor_chave(resposta.chave_acesso, VersaoLeiaute.V1_02)
        assert partes.serie_dps == "00007" and partes.inscricao == CNPJ
        lida = ler_nfse(resposta.nfse_xml)
        assert lida.versao is VersaoLeiaute.V1_02
        assert lida.emit_repres == EmitenteRepresentado("3", CNPJ)
        assert conferir_serie_na_chave(lida) is True

    def test_101_nao_leva_representacao(self) -> None:
        adapter = SefinMockAdapter(representacao=("1", "11144477735"))
        resposta = adapter.emitir(dps_para_bytes(_entrada(versao_leiaute=VersaoLeiaute.V1_01)))
        assert ler_nfse(resposta.nfse_xml).emit_repres is None
        assert resposta.chave_acesso.isdigit()

    def test_representacao_por_cpf(self) -> None:
        resposta = SefinMockAdapter(representacao=("1", "11144477735")).emitir(
            dps_para_bytes(_entrada())
        )
        assert b"<CPF>11144477735</CPF></emitRepres>" in resposta.nfse_xml

    @pytest.mark.parametrize("identificador", [None, "DPS123"])
    def test_chave_102_sem_id_legivel_cai_nos_digitos(self, identificador: str | None) -> None:
        chave = _chave_simulada(identificador, VersaoLeiaute.V1_02)
        assert chave.isdigit() and perfil(VersaoLeiaute.V1_02).chave_valida(chave)

    def test_xml_quebrado_no_duble_e_101(self) -> None:
        adapter = SefinMockAdapter()
        assert adapter.emitir(b"<nao-fechado>").chave_acesso.isdigit()
        assert b'versao="1.01"' in adapter.registrar_evento(CHAVE_101, b"<quebrado").evento_xml

    @pytest.mark.parametrize(
        ("versao", "chave"), [(VersaoLeiaute.V1_01, CHAVE_101), (VersaoLeiaute.V1_02, CHAVE_102)]
    )
    def test_evento_do_duble_valida_no_xsd_e_guarda_por_codigo(
        self, versao: VersaoLeiaute, chave: str
    ) -> None:
        """O dublê devolve o `evento` do XSD da versão, um por sequência, e o acha pelo código do tipo."""
        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
        schema = _schema(versao, "evento")
        adapter = SefinMockAdapter()
        dados = {"chave": chave, "cnpj_autor": CNPJ, "ambiente": "2", "dh_evento": DH}
        for codigo, campos in (
            ("202201", {}),
            ("202205", {"cMotivo": "9", "xMotivo": MOTIVO}),
            ("101101", {"cMotivo": "1", "xMotivo": MOTIVO}),
        ):
            pedido = construir_evento(codigo, campos=campos, versao=versao, **dados)
            assinado = assinar_pedido_evento(pedido, certificado)
            for sequencia in (1, 2):
                xml = adapter.registrar_evento(chave, assinado).evento_xml
                assert _erros(schema, xml) == []
                assert adapter.consultar_evento(chave, codigo, sequencia) == xml
                lidos = conferir_prova(
                    xml, chave=chave, codigo=codigo, sequencia=sequencia, tp_amb="2"
                )
                assert lidos == campos

    @pytest.mark.parametrize("versao", list(VersaoLeiaute))
    def test_105102_do_duble_so_difere_do_xsd_pela_assinatura(self, versao: VersaoLeiaute) -> None:
        adapter = SefinMockAdapter()
        dps = dps_para_bytes(_entrada(versao_leiaute=versao)).decode()
        subst = (
            f"<subst><chSubstda>{CHAVE_101}</chSubstda><cMotivo>99</cMotivo>"
            f"<xMotivo>{MOTIVO}</xMotivo></subst>"
        )
        adapter.emitir(re.sub("<prest>", f"{subst}<prest>", dps, count=1).encode())
        xml = adapter.consultar_evento(CHAVE_101, "105102")
        assert xml is not None
        (erro,) = _erros(_schema(versao, "evento"), xml)
        assert "Signature" in erro

    def test_evento_sai_na_versao_do_pedido(self) -> None:
        resposta = SefinMockAdapter().registrar_evento(CHAVE_102, b'<pedRegEvento versao="1.02"/>')
        assert b'versao="1.02"' in resposta.evento_xml


class TestDocumentoAutorizado:
    @pytest.mark.parametrize(
        ("autorizado", "assinado", "esperado"),
        [
            ('<NFSe versao="1.02"/>', '<DPS versao="1.01"/>', VersaoLeiaute.V1_02),
            (None, '<DPS versao="1.02"/>', VersaoLeiaute.V1_02),
            (None, None, VersaoLeiaute.V1_01),
        ],
    )
    def test_versao_da_nota(self, autorizado, assinado, esperado) -> None:
        """Produção segue a nota; a homologação trabalha só no 1.02."""
        for ambiente, versao in (
            (AmbienteFiscal.PRODUCAO, esperado),
            (AmbienteFiscal.HOMOLOGACAO, VersaoLeiaute.V1_02),
        ):
            documento = SimpleNamespace(
                xml_autorizado=autorizado, xml_assinado=assinado, ambiente=ambiente
            )
            assert DocumentoAutorizado(documento, CHAVE_102).versao_leiaute is versao  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# DANFSe (NT 008 v1.03.01)
# ---------------------------------------------------------------------------
def test_danfse_cabecalho_v21() -> None:
    """NT 008 v1.03.01, item 2.4.3: a descrição do cabeçalho passa a ser "DANFSe v2.1"."""
    import io

    from app.danfse.parser import parse_danfse
    from app.danfse.render import gerar_danfse
    from pypdf import PdfReader

    xml = SefinMockAdapter(AmbienteFiscal.PRODUCAO).emitir(dps_para_bytes(_entrada())).nfse_xml
    texto = PdfReader(io.BytesIO(gerar_danfse(parse_danfse(xml)))).pages[0].extract_text()
    assert "DANFSe v2.1" in texto and "DANFSe v2.0" not in texto
    # O rodapé diz o escopo do oráculo: campos conferidos com o gerador 1.0.0, que é da NT 008 v1.02.
    assert "gerador oficial 1.0.0 (NT 008 v1.02)" in " ".join(texto.split())
