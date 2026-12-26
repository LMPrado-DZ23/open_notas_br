"""Eventos de MDF-e: montagem, assinatura, validação nos XSD oficiais e leitura do retorno.

O que estes testes fixam, e por que cada um existe:

- **`descEvento` vem do XSD** (enumeração oficial de cada evento), não de memória;
- **o `Id` usa 2 dígitos de sequência até 99 e 3 a partir de 100** (MOC 3.00b, 5.1.1) — e o `pattern` do
  schema aceita exatamente essas duas larguras;
- **a parte específica é validada no XSD do tipo**: `detEvento` é `xs:any` com `skip`, então o schema do
  `eventoMDFe` sozinho aceitaria um detalhe torto;
- **`retEventoMDFe` separa registro de recusa**: `135`, `134` e `136` registram (MOC 5.1.7), `631` é
  duplicidade (regra J08) e o resto é rejeição;
- **entrada inválida é recusada antes da rede**.
"""

from __future__ import annotations

from datetime import date

import pytest
from app.certificates.cofre import CertificadoA1
from app.core.schemas import raiz_schemas
from app.mdfe import evento as construtor
from app.mdfe.evento import (
    DESC_CANCELAMENTO,
    DESC_ENCERRAMENTO,
    DESC_INCLUSAO_CONDUTOR,
    DESC_INCLUSAO_DFE,
    SCHEMA_DO_TIPO,
    SERVICO,
    TIPO_CANCELAMENTO,
    TIPO_ENCERRAMENTO,
    TIPO_INCLUSAO_CONDUTOR,
    TIPO_INCLUSAO_DFE,
    Cancelamento,
    DocumentoIncluido,
    Encerramento,
    ErroEventoMDFe,
    InclusaoCondutor,
    InclusaoDFe,
    assinar,
    enviar_evento,
    identificador,
    montar,
    montar_cancelamento,
    montar_encerramento,
    montar_inclusao_condutor,
    montar_inclusao_dfe,
)
from app.mdfe.evento_retorno import (
    CSTAT_DUPLICADO,
    CSTAT_REGISTRADO,
    ErroRetornoEventoMDFe,
    interpretar_retorno,
    montar_proc,
)
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_transporte_schemas import CHAVE_DOC, CHAVE_DOC_2, CHAVE_MDFE

NS = "http://www.portalfiscal.inf.br/mdfe"
CHAVE = CHAVE_MDFE
CNPJ = "11222333000181"
PROTOCOLO = "135260000000077"
JUSTIFICATIVA = "erro de digitacao no valor da carga"
DIR = raiz_schemas() / "mdfe-3.00"


@pytest.fixture(scope="module")
def certificado():
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def enumeracoes(arquivo: str, elemento: str) -> list[str]:
    """Enumerações do elemento, lidas do próprio schema oficial."""
    raiz = etree.parse(str(DIR / arquivo)).getroot()
    valores: list[str] = []
    for alvo in raiz.iter():
        if etree.QName(alvo).localname == "element" and alvo.get("name") == elemento:
            valores.extend(
                item.get("value") or ""
                for item in alvo.iter()
                if etree.QName(item).localname == "enumeration"
            )
    return valores


def schema(arquivo: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(DIR / arquivo)))


def detalhe(xml: bytes) -> etree._Element:
    """O filho de `detEvento`, reparseado como documento próprio para validar no XSD do tipo."""
    raiz = etree.fromstring(xml)
    return etree.fromstring(etree.tostring(raiz.find(f".//{{{NS}}}detEvento")[0]))  # type: ignore[index]


def texto(xml: bytes, tag: str) -> str | None:
    return etree.fromstring(xml).findtext(f".//{{{NS}}}{tag}")


def ret_evento(
    cstat: str = "135",
    *,
    tipo: str = TIPO_CANCELAMENTO,
    sequencia: int = 1,
    chave: str = CHAVE,
    motivo: str = "Evento registrado e vinculado a MDF-e",
    protocolo: str | None = "935260000000123",
    com_vinculo: bool = True,
    tp_amb: str = "2",
) -> bytes:
    """`retEventoMDFe` sintético, na ordem do `TRetEvento` de `eventoMDFeTiposBasico_v3.00.xsd`."""
    vinculo = ""
    if com_vinculo:
        vinculo = (
            f"<chMDFe>{chave}</chMDFe><tpEvento>{tipo}</tpEvento><xEvento>Evento</xEvento>"
            f"<nSeqEvento>{sequencia}</nSeqEvento>"
        )
        if protocolo:
            vinculo += (
                f"<dhRegEvento>2026-12-03T10:00:00-03:00</dhRegEvento><nProt>{protocolo}</nProt>"
            )
    return (
        f'<retEventoMDFe xmlns="{NS}" versao="3.00"><infEvento><tpAmb>{tp_amb}</tpAmb>'
        f"<verAplic>RS20260101</verAplic><cOrgao>52</cOrgao><cStat>{cstat}</cStat>"
        f"<xMotivo>{motivo}</xMotivo>{vinculo}</infEvento></retEventoMDFe>"
    ).encode()


class TestParametrosDoServico:
    """Serviço, método e wrapper do MOC MDF-e 3.00b (itens 4.2 e 5)."""

    def test_soap_e_12(self) -> None:
        assert SERVICO.soap_versao == "1.2"

    def test_wrapper_e_mdfe_dados_msg(self) -> None:
        assert SERVICO.elemento_dados == "mdfeDadosMsg"

    def test_namespace_e_do_servico_de_evento(self) -> None:
        assert SERVICO.ns_servico == "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeRecepcaoEvento"

    def test_acao_e_o_metodo_do_evento(self) -> None:
        assert f"{SERVICO.ns_servico}/mdfeRecepcaoEvento" == SERVICO.acao

    def test_cada_tipo_aponta_para_um_schema_que_existe(self) -> None:
        for arquivo in SCHEMA_DO_TIPO.values():
            assert (DIR / arquivo).is_file(), arquivo


class TestTextosOficiais:
    @pytest.mark.parametrize(
        ("descricao", "arquivo"),
        [
            (DESC_CANCELAMENTO, "evCancMDFe_v3.00.xsd"),
            (DESC_ENCERRAMENTO, "evEncMDFe_v3.00.xsd"),
            (DESC_INCLUSAO_CONDUTOR, "evIncCondutorMDFe_v3.00.xsd"),
            (DESC_INCLUSAO_DFE, "evInclusaoDFeMDFe_v3.00.xsd"),
        ],
    )
    def test_desc_evento_e_o_do_schema(self, descricao: str, arquivo: str) -> None:
        assert descricao in enumeracoes(arquivo, "descEvento")


class TestIdentificador:
    def test_dois_digitos_ate_99(self) -> None:
        assert identificador(tipo=TIPO_CANCELAMENTO, chave=CHAVE, n_seq=1) == (f"ID110111{CHAVE}01")
        assert identificador(tipo=TIPO_INCLUSAO_DFE, chave=CHAVE, n_seq=99).endswith("99")
        assert len(identificador(tipo=TIPO_INCLUSAO_DFE, chave=CHAVE, n_seq=99)) == 54

    def test_tres_digitos_a_partir_de_100(self) -> None:
        valor = identificador(tipo=TIPO_INCLUSAO_DFE, chave=CHAVE, n_seq=100)
        assert valor.endswith("100")
        assert len(valor) == 55

    @pytest.mark.parametrize("n_seq", [1, 99, 100, 999])
    def test_as_duas_larguras_passam_no_schema(self, certificado, n_seq: int) -> None:
        bruto = montar_inclusao_condutor(
            chave=CHAVE,
            cnpj=CNPJ,
            nome="JOAO DA SILVA",
            cpf="12345678909",
            n_seq=n_seq,
            ambiente="2",
        )
        assinado = assinar(bruto, certificado)
        assert texto(assinado, "nSeqEvento") == str(n_seq)


class TestCancelamento:
    def test_monta_na_ordem_do_xsd(self) -> None:
        xml = montar_cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa=JUSTIFICATIVA,
            ambiente="2",
        )
        dados = detalhe(xml)
        assert etree.QName(dados).localname == "evCancMDFe"
        assert [etree.QName(filho).localname for filho in dados] == [
            "descEvento",
            "nProt",
            "xJust",
        ]
        assert texto(xml, "tpEvento") == TIPO_CANCELAMENTO
        assert texto(xml, "nProt") == PROTOCOLO
        assert texto(xml, "cOrgao") == CHAVE[:2]
        assert texto(xml, "CNPJ") == CNPJ
        assert schema("evCancMDFe_v3.00.xsd").validate(dados)

    def test_assinado_passa_no_xsd_do_evento(self, certificado) -> None:
        assinado = assinar(
            montar_cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa=JUSTIFICATIVA,
                ambiente="2",
            ),
            certificado,
        )
        raiz = etree.fromstring(assinado)
        assert schema("eventoMDFe_v3.00.xsd").validate(raiz)
        assert raiz.find("{http://www.w3.org/2000/09/xmldsig#}Signature") is not None

    def test_data_do_evento_tem_fuso(self) -> None:
        xml = montar_cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa=JUSTIFICATIVA,
            ambiente="2",
        )
        assert (texto(xml, "dhEvento") or "").endswith("-03:00")

    def test_data_do_evento_informada_e_preservada(self) -> None:
        xml = montar_cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa=JUSTIFICATIVA,
            dh_evento="2026-12-03T10:00:00-03:00",
            ambiente="2",
        )
        assert texto(xml, "dhEvento") == "2026-12-03T10:00:00-03:00"

    def test_justificativa_tem_espacos_normalizados(self) -> None:
        xml = montar_cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa="  erro   de digitacao  no valor ",
            ambiente="2",
        )
        assert texto(xml, "xJust") == "erro de digitacao no valor"

    @pytest.mark.parametrize("justificativa", ["curta", "x" * 256, "   "])
    def test_justificativa_fora_da_faixa(self, justificativa: str) -> None:
        with pytest.raises(ErroEventoMDFe, match="justificativa"):
            montar_cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa=justificativa,
                ambiente="2",
            )

    @pytest.mark.parametrize("protocolo", ["  ", "123", "13526000000007A"])
    def test_protocolo_fora_do_formato(self, protocolo: str) -> None:
        with pytest.raises(ErroEventoMDFe, match="protocolo"):
            montar_cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo=protocolo,
                justificativa=JUSTIFICATIVA,
                ambiente="2",
            )

    @pytest.mark.parametrize("chave", ["1", "A" * 44, CHAVE + "0"])
    def test_chave_invalida(self, chave: str) -> None:
        with pytest.raises(ErroEventoMDFe, match="chave do MDF-e"):
            montar_cancelamento(
                chave=chave,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa=JUSTIFICATIVA,
                ambiente="2",
            )

    def test_cnpj_invalido(self) -> None:
        with pytest.raises(ErroEventoMDFe, match="CNPJ"):
            montar_cancelamento(
                chave=CHAVE,
                cnpj="123",
                protocolo=PROTOCOLO,
                justificativa=JUSTIFICATIVA,
                ambiente="2",
            )

    def test_ambiente_invalido(self) -> None:
        with pytest.raises(ErroEventoMDFe, match="ambiente"):
            montar_cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa=JUSTIFICATIVA,
                ambiente="3",
            )

    @pytest.mark.parametrize("n_seq", [0, 1000])
    def test_sequencia_fora_da_faixa(self, n_seq: int) -> None:
        with pytest.raises(ErroEventoMDFe, match="sequência"):
            montar_cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa=JUSTIFICATIVA,
                n_seq=n_seq,
                ambiente="2",
            )


class TestEncerramento:
    def _montar(self, **extra) -> bytes:
        dados = {
            "chave": CHAVE,
            "cnpj": CNPJ,
            "protocolo": PROTOCOLO,
            "data": date(2026, 12, 3),
            "c_uf": "52",
            "c_mun": "5208707",
            "ambiente": "2",
        }
        dados.update(extra)
        return montar_encerramento(**dados)

    def test_monta_na_ordem_do_xsd(self) -> None:
        xml = self._montar()
        dados = detalhe(xml)
        assert etree.QName(dados).localname == "evEncMDFe"
        assert [etree.QName(filho).localname for filho in dados] == [
            "descEvento",
            "nProt",
            "dtEnc",
            "cUF",
            "cMun",
        ]
        assert texto(xml, "tpEvento") == TIPO_ENCERRAMENTO
        assert texto(xml, "dtEnc") == "2026-12-03"
        assert schema("evEncMDFe_v3.00.xsd").validate(dados)

    def test_assinado_passa_nos_dois_schemas(self, certificado) -> None:
        assinado = assinar(self._montar(), certificado)
        assert schema("eventoMDFe_v3.00.xsd").validate(etree.fromstring(assinado))
        assert schema("evEncMDFe_v3.00.xsd").validate(detalhe(assinado))

    def test_encerramento_no_exterior_passa_no_schema(self, certificado) -> None:
        """`TCodUfIBGE_EX` aceita 99 (exterior); o município correspondente é 9999999 (MOC 6.2.1, K04)."""
        assinado = assinar(self._montar(c_uf="99", c_mun="9999999"), certificado)
        assert texto(assinado, "cUF") == "99"

    def test_uf_fora_da_tabela_e_recusada_pelo_schema_do_tipo(self, certificado) -> None:
        """É o segundo passo da validação que pega: o schema genérico não olha dentro de `detEvento`."""
        with pytest.raises(ErroEventoMDFe, match="detalhe do evento 110112"):
            assinar(self._montar(c_uf="00"), certificado)

    @pytest.mark.parametrize(
        ("campo", "valor", "trecho"),
        [
            ("c_uf", "5", "UF de encerramento"),
            ("c_mun", "52087", "município de encerramento"),
            ("protocolo", "", "protocolo"),
        ],
    )
    def test_campo_fora_do_formato(self, campo: str, valor: str, trecho: str) -> None:
        with pytest.raises(ErroEventoMDFe, match=trecho):
            self._montar(**{campo: valor})


class TestInclusaoDeCondutor:
    def test_monta_na_ordem_do_xsd(self) -> None:
        xml = montar_inclusao_condutor(
            chave=CHAVE,
            cnpj=CNPJ,
            nome="  JOAO   DA SILVA ",
            cpf="12345678909",
            n_seq=2,
            ambiente="2",
        )
        dados = detalhe(xml)
        assert etree.QName(dados).localname == "evIncCondutorMDFe"
        assert [etree.QName(filho).localname for filho in dados] == ["descEvento", "condutor"]
        condutor = dados.find(f"{{{NS}}}condutor")
        assert [etree.QName(filho).localname for filho in condutor] == ["xNome", "CPF"]  # type: ignore[union-attr]
        assert texto(xml, "xNome") == "JOAO DA SILVA"
        assert texto(xml, "tpEvento") == TIPO_INCLUSAO_CONDUTOR
        assert texto(xml, "nSeqEvento") == "2"
        assert schema("evIncCondutorMDFe_v3.00.xsd").validate(dados)

    def test_assinado_passa_nos_dois_schemas(self, certificado) -> None:
        assinado = assinar(
            montar_inclusao_condutor(
                chave=CHAVE,
                cnpj=CNPJ,
                nome="JOAO DA SILVA",
                cpf="12345678909",
                ambiente="2",
            ),
            certificado,
        )
        assert schema("eventoMDFe_v3.00.xsd").validate(etree.fromstring(assinado))
        assert schema("evIncCondutorMDFe_v3.00.xsd").validate(detalhe(assinado))

    @pytest.mark.parametrize("nome", ["J", "x" * 61])
    def test_nome_fora_da_faixa(self, nome: str) -> None:
        with pytest.raises(ErroEventoMDFe, match="nome do condutor"):
            montar_inclusao_condutor(
                chave=CHAVE,
                cnpj=CNPJ,
                nome=nome,
                cpf="12345678909",
                ambiente="2",
            )

    @pytest.mark.parametrize("cpf", ["123", "1234567890A", "123456789091"])
    def test_cpf_fora_do_formato(self, cpf: str) -> None:
        with pytest.raises(ErroEventoMDFe, match="CPF do condutor"):
            montar_inclusao_condutor(
                chave=CHAVE,
                cnpj=CNPJ,
                nome="JOAO DA SILVA",
                cpf=cpf,
                ambiente="2",
            )


class TestInclusaoDeDFe:
    DOCUMENTOS = (
        DocumentoIncluido(c_mun_descarga="5208707", x_mun_descarga="GOIANIA", chave_nfe=CHAVE_DOC),
        DocumentoIncluido(
            c_mun_descarga="5201108", x_mun_descarga="ANAPOLIS", chave_nfe=CHAVE_DOC_2
        ),
    )

    def _montar(self, **extra) -> bytes:
        dados = {
            "chave": CHAVE,
            "cnpj": CNPJ,
            "protocolo": PROTOCOLO,
            "c_mun_carrega": "5208707",
            "x_mun_carrega": "GOIANIA",
            "documentos": self.DOCUMENTOS,
            "ambiente": "2",
        }
        dados.update(extra)
        return montar_inclusao_dfe(**dados)

    def test_monta_na_ordem_do_xsd(self) -> None:
        xml = self._montar()
        dados = detalhe(xml)
        # O arquivo chama evInclusaoDFeMDFe; o elemento, evIncDFeMDFe.
        assert etree.QName(dados).localname == "evIncDFeMDFe"
        assert [etree.QName(filho).localname for filho in dados] == [
            "descEvento",
            "nProt",
            "cMunCarrega",
            "xMunCarrega",
            "infDoc",
            "infDoc",
        ]
        primeiro = dados.find(f"{{{NS}}}infDoc")
        assert [etree.QName(filho).localname for filho in primeiro] == [  # type: ignore[union-attr]
            "cMunDescarga",
            "xMunDescarga",
            "chNFe",
        ]
        assert texto(xml, "tpEvento") == TIPO_INCLUSAO_DFE
        assert schema("evInclusaoDFeMDFe_v3.00.xsd").validate(dados)

    def test_assinado_passa_nos_dois_schemas(self, certificado) -> None:
        assinado = assinar(self._montar(), certificado)
        assert schema("eventoMDFe_v3.00.xsd").validate(etree.fromstring(assinado))
        assert schema("evInclusaoDFeMDFe_v3.00.xsd").validate(detalhe(assinado))
        assert texto(assinado, "descEvento") == "Inclusao DF-e"

    def test_sem_documentos(self) -> None:
        with pytest.raises(ErroEventoMDFe, match="ao menos um documento"):
            self._montar(documentos=())

    @pytest.mark.parametrize(
        ("extra", "trecho"),
        [
            ({"c_mun_carrega": "52"}, "município de carregamento"),
            ({"x_mun_carrega": "G"}, "nome do município de carregamento"),
            ({"protocolo": "1"}, "protocolo"),
            (
                {"documentos": (DocumentoIncluido("52", "GOIANIA", CHAVE_DOC),)},
                "município de descarga",
            ),
            (
                {"documentos": (DocumentoIncluido("5208707", "G", CHAVE_DOC),)},
                "nome do município de descarga",
            ),
            (
                {"documentos": (DocumentoIncluido("5208707", "GOIANIA", "123"),)},
                "chave da NF-e",
            ),
        ],
    )
    def test_campo_fora_do_formato(self, extra: dict, trecho: str) -> None:
        with pytest.raises(ErroEventoMDFe, match=trecho):
            self._montar(**extra)


class TestMontarPorPedido:
    """`montar()` é a porta do serviço: cada pedido cai no montador do seu tipo."""

    @pytest.mark.parametrize(
        ("pedido", "tipo"),
        [
            (Cancelamento(justificativa=JUSTIFICATIVA), TIPO_CANCELAMENTO),
            (Encerramento(data=date(2026, 12, 3), c_uf="52", c_mun="5208707"), TIPO_ENCERRAMENTO),
            (InclusaoCondutor(nome="JOAO DA SILVA", cpf="12345678909"), TIPO_INCLUSAO_CONDUTOR),
            (
                InclusaoDFe(
                    c_mun_carrega="5208707",
                    x_mun_carrega="GOIANIA",
                    documentos=TestInclusaoDeDFe.DOCUMENTOS,
                ),
                TIPO_INCLUSAO_DFE,
            ),
        ],
    )
    def test_cada_pedido_gera_o_seu_tipo(self, certificado, pedido, tipo: str) -> None:
        bruto = montar(pedido, chave=CHAVE, cnpj=CNPJ, protocolo=PROTOCOLO, n_seq=1, ambiente="2")
        assert texto(bruto, "tpEvento") == tipo
        assert construtor.TIPO_DO_PEDIDO[type(pedido)] == tipo
        assinar(bruto, certificado)


class TestValidacao:
    def test_sem_assinatura_o_schema_recusa(self) -> None:
        bruto = montar_cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa=JUSTIFICATIVA,
            ambiente="2",
        )
        with pytest.raises(ErroEventoMDFe, match="evento recusado pelo schema"):
            construtor._validar(bruto)

    def test_tipo_sem_schema_e_recusado(self, certificado) -> None:
        """Evento que este motor não modela não passa por não ter com o que validar o detalhe."""
        raiz, det = construtor._cabecalho_evento(
            chave=CHAVE, tipo="110199", cnpj=CNPJ, n_seq=1, ambiente="2", dh_evento=None
        )
        etree.SubElement(det, f"{{{NS}}}evSemModelo")
        assinado = construtor._assinar(construtor._serializar(raiz), certificado)
        with pytest.raises(ErroEventoMDFe, match="sem schema"):
            construtor._validar(assinado)


class TestEnvio:
    async def test_recusa_evento_sem_assinatura(self) -> None:
        bruto = montar_cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa=JUSTIFICATIVA,
            ambiente="2",
        )
        with pytest.raises(ErroEventoMDFe, match="assinado"):
            await enviar_evento(None, url="https://exemplo.invalid", evento_assinado=bruto)  # type: ignore[arg-type]

    async def test_envelope_usa_o_wrapper_e_o_namespace_do_servico(self, certificado) -> None:
        from app.nfe.transporte import ClienteSefaz

        capturado: dict[str, bytes | str] = {}

        class Dublê:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                capturado["url"] = url
                capturado["corpo"] = corpo
                return (
                    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope">'
                    b"<soap:Body>" + ret_evento() + b"</soap:Body></soap:Envelope>"
                )

        assinado = assinar(
            montar_cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa=JUSTIFICATIVA,
                ambiente="2",
            ),
            certificado,
        )
        resposta = await enviar_evento(
            ClienteSefaz(Dublê()), url="https://exemplo.invalid/ws", evento_assinado=assinado
        )

        envelope = etree.fromstring(capturado["corpo"])  # type: ignore[arg-type]
        assert etree.QName(envelope).namespace == "http://www.w3.org/2003/05/soap-envelope"
        dados = envelope.find(f".//{{{SERVICO.ns_servico}}}{SERVICO.elemento_dados}")
        assert dados is not None
        assert etree.QName(dados[0]).localname == "eventoMDFe"
        # O que viaja dentro do envelope continua válido no schema oficial.
        assert schema("eventoMDFe_v3.00.xsd").validate(etree.fromstring(etree.tostring(dados[0])))
        assert interpretar_retorno(resposta.elemento).registrado


class TestRetorno:
    def test_fixture_de_sucesso_esta_no_leiaute_oficial(self) -> None:
        assert schema("retEventoMDFe_v3.00.xsd").validate(etree.fromstring(ret_evento()))

    def test_fixture_de_rejeicao_esta_no_leiaute_oficial(self) -> None:
        rejeicao = ret_evento("220", motivo="Rejeicao: MDF-e autorizado ha mais de 24 horas")
        assert schema("retEventoMDFe_v3.00.xsd").validate(etree.fromstring(rejeicao))
        enxuta = ret_evento("215", motivo="Rejeicao: Falha no schema XML", com_vinculo=False)
        assert schema("retEventoMDFe_v3.00.xsd").validate(etree.fromstring(enxuta))

    def test_135_e_registro(self) -> None:
        resultado = interpretar_retorno(ret_evento())
        assert resultado.registrado is True
        assert resultado.duplicado is False
        assert resultado.aceito is True
        assert resultado.cstat == "135"
        assert resultado.chave == CHAVE
        assert resultado.tipo_evento == TIPO_CANCELAMENTO
        assert resultado.sequencia == "1"
        assert resultado.protocolo == "935260000000123"
        assert resultado.registrado_em == "2026-12-03T10:00:00-03:00"
        assert resultado.ambiente == "2"

    def test_ambiente_do_retorno_e_lido(self) -> None:
        assert interpretar_retorno(ret_evento(tp_amb="1")).ambiente == "1"

    @pytest.mark.parametrize("cstat", sorted(CSTAT_REGISTRADO))
    def test_todo_cstat_de_registro_do_moc_e_aceite(self, cstat: str) -> None:
        """MOC 5.1.7: 135 vincula, 136 registra sem vínculo e 134 registra com alerta de situação."""
        assert {"134", "135", "136"} == CSTAT_REGISTRADO
        assert interpretar_retorno(ret_evento(cstat)).registrado is True

    def test_631_e_duplicidade(self) -> None:
        assert {"631"} == CSTAT_DUPLICADO
        resultado = interpretar_retorno(
            ret_evento("631", motivo="Rejeicao: Duplicidade de evento", protocolo=None)
        )
        assert resultado.duplicado is True
        assert resultado.registrado is False
        assert resultado.aceito is True
        assert resultado.protocolo is None

    def test_rejeicao_traz_motivo(self) -> None:
        resultado = interpretar_retorno(
            ret_evento("220", motivo="Rejeicao: MDF-e autorizado ha mais de 24 horas")
        )
        assert resultado.aceito is False
        assert resultado.cstat == "220"
        assert "24 horas" in (resultado.motivo or "")

    def test_rejeicao_sem_vinculo(self) -> None:
        resultado = interpretar_retorno(ret_evento("215", com_vinculo=False))
        assert resultado.aceito is False
        assert resultado.chave is None
        assert resultado.sequencia is None

    def test_aceita_elemento_ja_parseado_e_dentro_de_envelope(self) -> None:
        raiz = etree.fromstring(ret_evento())
        assert interpretar_retorno(raiz).cstat == "135"
        envelope = etree.fromstring(b"<Body>" + ret_evento("134") + b"</Body>")
        assert interpretar_retorno(envelope).cstat == "134"

    def test_resposta_com_doctype_e_recusada(self) -> None:
        with pytest.raises(ErroRetornoEventoMDFe, match="DOCTYPE"):
            interpretar_retorno(b"<!DOCTYPE x><retEventoMDFe/>")

    def test_resposta_mal_formada(self) -> None:
        with pytest.raises(ErroRetornoEventoMDFe, match="mal formada"):
            interpretar_retorno(b"<retEventoMDFe")

    def test_resposta_de_outro_servico(self) -> None:
        with pytest.raises(ErroRetornoEventoMDFe, match="não é retEventoMDFe"):
            interpretar_retorno(f'<retConsSitMDFe xmlns="{NS}"/>'.encode())

    def test_resposta_sem_cstat(self) -> None:
        with pytest.raises(ErroRetornoEventoMDFe, match="cStat"):
            interpretar_retorno(
                f'<retEventoMDFe xmlns="{NS}" versao="3.00"><infEvento/></retEventoMDFe>'.encode()
            )


class TestDetalheCanonico:
    """O que identifica "o mesmo pedido" entre duas tentativas é o `detEvento`, não o XML inteiro."""

    def test_mesmo_pedido_em_momentos_diferentes_tem_o_mesmo_detalhe(self, certificado) -> None:
        primeiro = assinar(
            montar_inclusao_condutor(
                chave=CHAVE,
                cnpj=CNPJ,
                nome="JOAO DA SILVA",
                cpf="12345678909",
                dh_evento="2026-12-03T10:00:00-03:00",
                ambiente="2",
            ),
            certificado,
        )
        segundo = montar_inclusao_condutor(
            chave=CHAVE,
            cnpj=CNPJ,
            nome="JOAO DA SILVA",
            cpf="12345678909",
            dh_evento="2026-12-03T10:05:00-03:00",
            ambiente="2",
        )
        assert primeiro != segundo
        assert construtor.detalhe_canonico(primeiro) == construtor.detalhe_canonico(segundo)

    def test_pedido_diferente_tem_detalhe_diferente(self) -> None:
        um = montar_inclusao_condutor(
            chave=CHAVE,
            cnpj=CNPJ,
            nome="JOAO DA SILVA",
            cpf="12345678909",
            ambiente="2",
        )
        outro = montar_inclusao_condutor(
            chave=CHAVE,
            cnpj=CNPJ,
            nome="MARIA DE SOUZA",
            cpf="98765432100",
            ambiente="2",
        )
        assert construtor.detalhe_canonico(um) != construtor.detalhe_canonico(outro)


class TestProcEvento:
    def test_proc_passa_no_schema_oficial(self, certificado) -> None:
        assinado = assinar(
            montar_cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa=JUSTIFICATIVA,
                ambiente="2",
            ),
            certificado,
        )
        proc = montar_proc(assinado, etree.fromstring(ret_evento()))
        raiz = etree.fromstring(proc)
        assert etree.QName(raiz).localname == "procEventoMDFe"
        assert [etree.QName(filho).localname for filho in raiz] == ["eventoMDFe", "retEventoMDFe"]
        assert schema("procEventoMDFe_v3.00.xsd").validate(raiz), schema(
            "procEventoMDFe_v3.00.xsd"
        ).error_log

    def test_proc_extrai_o_retorno_de_dentro_do_envelope(self, certificado) -> None:
        assinado = assinar(
            montar_cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa=JUSTIFICATIVA,
                ambiente="2",
            ),
            certificado,
        )
        envelope = etree.fromstring(b"<Body>" + ret_evento() + b"</Body>")
        raiz = etree.fromstring(montar_proc(assinado, envelope))
        assert schema("procEventoMDFe_v3.00.xsd").validate(raiz)


def test_proc_fora_do_xsd_nao_e_prova() -> None:
    from app.mdfe.evento_retorno import ErroRetornoEventoMDFe, validar_proc

    with pytest.raises(ErroRetornoEventoMDFe, match="fora do leiaute"):
        validar_proc(b'<procEventoMDFe xmlns="http://www.portalfiscal.inf.br/mdfe" versao="3.00"/>')


def test_detalhe_da_confirmacao_nao_depende_do_cnpj() -> None:
    """`evConfirmaServMDFe_v3.00.xsd`: o `detEvento` é `descEvento` + `nProt`; o CNPJ do autor fica fora dele."""
    from app.mdfe.evento_contratante import CNPJ_PROVISORIO

    def detalhe(cnpj: str) -> bytes:
        return construtor.detalhe_canonico(
            construtor.montar_confirmacao_servico(
                chave=CHAVE, cnpj=cnpj, protocolo="935260000000123", n_seq=1, ambiente="2"
            )
        )

    assert detalhe(CNPJ_PROVISORIO) == detalhe("11222333000181") == detalhe("99888777000166")
    assert b"CNPJ" not in detalhe("11222333000181")
