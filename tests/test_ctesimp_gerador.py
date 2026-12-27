"""Gerador do CT-e Simplificado: XSD oficial (documento e modal), regras locais da NT CT-e 2024.002 e totais do IBS/CBS.

Cada regra é provada pelo par recusa/aceite: o pedido válido de `tests.ctesimp_comum` passa no XSD oficial e uma
mudança mínima dele recebe a rejeição com o código da NT (e o `[nItem]` quando a regra é de item).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from app.certificates.cofre import CertificadoA1
from app.cte import PapelTomador, modais
from app.cte import ibscbs as reforma
from app.cte.comum import Endereco, IcmsUFFim
from app.cte.gerador import DocumentoNFe, Observacao, Pessoa, Substituicao
from app.ctesimp import ErroCTeSimp, validar
from app.ctesimp.gerador import (
    DocumentoAnterior,
    Municipio,
    gerar,
    gerar_assinado,
    totais_ibscbs,
    validar_regras,
)
from app.nfe.responsavel_tecnico import ResponsavelTecnico
from lxml import etree

from notasbr.chave import montar_chave
from tests.cte_comum import CNPJ, CNPJ_DESTINATARIO, CPF, chave_cte, chave_nfe
from tests.ctesimp_comum import NS, dados
from tests.test_fase2_certificado import SENHA, gerar_pfx

FUSO = timezone(timedelta(hours=-3))
CHAVE_ANTERIOR = montar_chave(
    c_uf="53",
    aamm="2611",
    cnpj=CNPJ_DESTINATARIO,
    modelo="57",
    serie="1",
    numero="7",
    tp_emis="1",
    c_nf="11112222",
)


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _texto(raiz: etree._Element, caminho: str) -> str | None:
    partes = "/".join(f"{{{NS}}}{p}" for p in caminho.split("/"))
    return raiz.findtext(partes)


def _entrega(indice: int = 0, **extra):
    base = dados().entregas[indice]
    return replace(base, **extra)


def _subcontratacao(*anteriores: DocumentoAnterior, **extra):
    return dados(
        tipo_servico="1",
        cfop="6353",
        entregas=(_entrega(documentos_nfe=(), documentos_anteriores=anteriores, **extra),),
        valor_total_dfe=Decimal("100.00"),
    )


# --------------------------------------------------------------------------------------- XSD e montagem


class TestXml:
    def test_pedido_completo_passa_no_xsd_e_na_ordem(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(), certificado))
        assert raiz.tag == f"{{{NS}}}CTeSimp"
        assert _texto(raiz, "infCte/ide/tpCTe") == "5"
        assert _texto(raiz, "infCte/ide/mod") == "57"
        assert _texto(raiz, "infCte/ide/tpAmb") == "2"
        itens = raiz.findall(f"{{{NS}}}infCte/{{{NS}}}det")
        assert [item.get("nItem") for item in itens] == ["1", "2"]
        assert [_texto(i, "infNFe/chNFe") for i in itens] == [chave_nfe(1), chave_nfe(2)]
        assert _texto(raiz, "infCte/total/vTPrest") == "100.00"
        assert _texto(raiz, "infCte/total/IBSCBSTot/vBCIBSCBS") == "100.00"
        assert _texto(raiz, "infCte/total/IBSCBSTot/gIBS/gIBSUF/vIBSUF") == "0.10"
        assert _texto(raiz, "infCte/total/IBSCBSTot/gIBS/vIBS") == "0.10"
        assert _texto(raiz, "infCte/total/IBSCBSTot/gCBS/vCBS") == "0.90"
        assert _texto(raiz, "infCte/infModal/rodo/RNTRC") == "12345678"
        assert raiz.find(f"{{{NS}}}infCTeSupl/{{{NS}}}qrCodCTe") is not None
        assert raiz.find(f"{{{NS}}}infCte/{{{NS}}}infRespTec") is None

    def test_grupos_opcionais_completos(self, certificado) -> None:
        completo = dados(
            detalhe_retira="RETIRA NO DEPOSITO",
            valor_liquido=Decimal("90.00"),
            entregas=(
                _entrega(0, valor_liquido=Decimal("45.00")),
                _entrega(1, valor_liquido=Decimal("45.00")),
            ),
            caracteristica_transporte="CARGA SECA",
            caracteristica_servico="ENTREGA PORTA",
            observacoes="OBSERVACAO GERAL",
            observacoes_contribuinte=(Observacao("PEDIDO", "123"),),
            observacoes_fisco=(Observacao("LEI", "ART 1"),),
            autorizados_xml=(CPF,),
            valor_total_tributos=Decimal("12.00"),
            informacoes_fisco="INFORMACAO AO FISCO",
            responsavel_tecnico=ResponsavelTecnico(
                CNPJ, "CONTATO TESTE", "contato@exemplo.invalido", "6232221111"
            ),
        )
        raiz = etree.fromstring(gerar_assinado(completo, certificado))
        assert _texto(raiz, "infCte/compl/xCaracAd") == "CARGA SECA"
        assert _texto(raiz, "infCte/compl/ObsCont/xTexto") == "123"
        assert _texto(raiz, "infCte/compl/ObsFisco/xTexto") == "ART 1"
        assert _texto(raiz, "infCte/total/vTPrestLiq") == "90.00"
        assert _texto(raiz, "infCte/det/vPrestLiq") == "45.00"
        assert _texto(raiz, "infCte/autXML/CPF") == CPF
        assert _texto(raiz, "infCte/infRespTec/xContato") == "CONTATO TESTE"
        assert raiz.find(f"{{{NS}}}infCte/{{{NS}}}infRespTec/{{{NS}}}hashCSRT") is None
        assert _texto(raiz, "infCte/imp/infAdFisco") == "INFORMACAO AO FISCO"

    def test_destinos_diferentes_por_item_sao_aceitos(self, certificado) -> None:
        """NT 2026.004 §8 revoga a G101a (370): itens com `cMunFim` diferentes, no mesmo UFFim."""
        aparecida = Municipio("5201405", "APARECIDA DE GOIANIA")
        goiania = Municipio("5208707", "GOIANIA")
        interno = dados(
            uf_fim="GO",
            cfop="5353",
            entregas=(_entrega(0, fim=goiania), _entrega(1, fim=aparecida)),
        )
        raiz = etree.fromstring(gerar_assinado(interno, certificado))
        assert [_texto(i, "cMunFim") for i in raiz.iterfind(f"{{{NS}}}infCte/{{{NS}}}det")] == [
            "5208707",
            "5201405",
        ]

    def test_exterior_nao_consulta_a_tabela_do_ibge(self) -> None:
        exterior = dados(
            uf_fim="EX",
            cfop="7358",
            entregas=(_entrega(0, fim=Municipio("9999999", "EXTERIOR")),),
            valor_total=Decimal("50.00"),
            valor_receber=Decimal("50.00"),
            valor_total_dfe=Decimal("50.00"),
        )
        assert _texto(gerar(exterior), "infCte/det/cMunFim") == "9999999"

    def test_substituicao_com_alteracao_do_tomador(self, certificado) -> None:
        substituto = dados(
            tipo_cte="6", substituicao=Substituicao(chave=chave_cte(numero=9), altera_tomador=True)
        )
        raiz = etree.fromstring(gerar_assinado(substituto, certificado))
        assert _texto(raiz, "infCte/infCteSub/chCte") == chave_cte(numero=9)
        assert _texto(raiz, "infCte/infCteSub/indAlteraToma") == "1"
        sem_alteracao = gerar(
            dados(tipo_cte="6", substituicao=Substituicao(chave=chave_cte(numero=9)))
        )
        assert _texto(sem_alteracao, "infCte/infCteSub/indAlteraToma") is None

    def test_offline_leva_dhcont_xjust_e_sign(self, certificado) -> None:
        offline = dados(
            chave=chave_cte(tp_emis="2"),
            tipo_emissao="2",
            dh_cont=datetime(2026, 11, 26, 11, 0, tzinfo=FUSO),
            justificativa="AUTORIZADOR FORA DO AR NO MOMENTO",
        )
        raiz = etree.fromstring(gerar_assinado(offline, certificado))
        assert _texto(raiz, "infCte/ide/tpEmis") == "2"
        assert _texto(raiz, "infCte/ide/xJust") == "AUTORIZADOR FORA DO AR NO MOMENTO"
        assert "&sign=" in (_texto(raiz, "infCTeSupl/qrCodCTe") or "")

    def test_partilha_icms_uf_fim(self, certificado) -> None:
        partilha = IcmsUFFim(
            base=Decimal("100.00"),
            percentual_fcp=Decimal("0.00"),
            aliquota_interna=Decimal("18.00"),
            aliquota_interestadual=Decimal("12.00"),
            valor_fcp=Decimal("0.00"),
            valor_uf_fim=Decimal("6.00"),
            valor_uf_inicio=Decimal("0.00"),
        )
        tomador = replace(dados().tomador, ie=None)
        raiz = etree.fromstring(
            gerar_assinado(
                dados(icms_uf_fim=partilha, ind_ie_tomador="9", tomador=tomador), certificado
            )
        )
        assert _texto(raiz, "infCte/imp/ICMSUFFim/vICMSUFFim") == "6.00"

    @pytest.mark.parametrize("modal", ["02", "03"])
    def test_modais_aereo_e_aquaviario_no_xsd_do_modal(self, certificado, modal) -> None:
        grupo = (
            modais.Aereo(
                data_prevista=date(2026, 11, 28),
                dimensao=None,
                manuseio=(),
                classe_tarifa="G",
                valor_tarifa=Decimal("10.00"),
            )
            if modal == "02"
            else modais.Aquaviario(
                valor_prestacao=Decimal("100.00"),
                afrmm=Decimal("0.00"),
                navio="NAVIO TESTE",
                direcao="N",
                irin="IRIN1",
            )
        )
        raiz = etree.fromstring(
            gerar_assinado(dados(modal=modal, rntrc=None, modal_dados=grupo), certificado)
        )
        assert (
            raiz.find(f"{{{NS}}}infCte/{{{NS}}}infModal/{{{NS}}}{modais.TAGS[modal]}") is not None
        )

    def test_ibscbs_do_simples_e_estorno_somados_nos_totais(self, certificado) -> None:
        simples = reforma.IbsCbs(
            cst="410",
            c_class_trib="410026",  # doação com estorno do crédito: o estorno só cabe com ele
            doacao=True,
            simples=reforma.SimplesNacional(
                aliquota_ibs=Decimal("0.10"),
                valor_ibs=Decimal("0.05"),
                aliquota_cbs=Decimal("0.90"),
                valor_cbs=Decimal("0.45"),
            ),
            estorno=reforma.EstornoCredito(valor_ibs=Decimal("0.01"), valor_cbs=Decimal("0.02")),
        )
        emitente = replace(dados().emitente, crt="1")
        caso = dados(
            emitente=emitente,
            entregas=(_entrega(0, ibscbs=simples), _entrega(1, ibscbs=simples)),
        )
        raiz = etree.fromstring(gerar_assinado(caso, certificado))
        total = "infCte/total/IBSCBSTot"
        assert _texto(raiz, f"{total}/vBCIBSCBS") == "0.00"
        assert _texto(raiz, f"{total}/gTribSN/vIBSSN") == "0.10"
        assert _texto(raiz, f"{total}/gTribSN/vCBSSN") == "0.90"
        assert _texto(raiz, f"{total}/gEstornoCred/vIBSEstCred") == "0.02"
        assert _texto(raiz, f"{total}/gEstornoCred/vCBSEstCred") == "0.04"

    def test_totais_com_diferimento_e_devolucao(self) -> None:
        parcela = reforma.Parcela(
            aliquota=Decimal("0.10"),
            valor=Decimal("0.02"),
            diferimento=reforma.Diferimento(Decimal("50.00"), Decimal("0.03")),
            devolucao=reforma.Devolucao(Decimal("0.00")),
        )
        valores = reforma.ValoresIbsCbs(
            base=Decimal("50.00"),
            ibs_uf=parcela,
            ibs_mun=reforma.Parcela(aliquota=Decimal("0"), valor=Decimal("0")),
            valor_ibs=Decimal("0.02"),
            cbs=reforma.Parcela(aliquota=Decimal("0.90"), valor=Decimal("0.45")),
        )
        tributo = reforma.IbsCbs(cst="000", c_class_trib="000001", valores=valores)
        totais = totais_ibscbs((_entrega(ibscbs=tributo), _entrega(ibscbs=tributo)))
        assert totais is not None
        assert totais.ibs_uf == reforma.TotalParcela(
            Decimal("0.06"), Decimal("0.00"), Decimal("0.04")
        )
        assert totais.simples is None and totais.estorno is None
        assert totais_ibscbs((_entrega(ibscbs=None),)) is None

    def test_sem_ibscbs_nos_itens_nao_ha_ibscbstot(self) -> None:
        sem = dados(
            entregas=(_entrega(0, ibscbs=None), _entrega(1, ibscbs=None)), valor_total_dfe=None
        )
        assert gerar(sem).find(f"{{{NS}}}infCte/{{{NS}}}total/{{{NS}}}IBSCBSTot") is None

    def test_desde_a_incidencia_o_total_do_dfe_soma_ibs_e_cbs(self) -> None:
        # IBS de 2027: 0,05 % + 0,05 % de 50,00 = 0,025 cada, informados 0,03 e 0,02 (tolerância de 0,01 da NT); CBS 10,4 % = 5,20.
        uf = reforma.Parcela(aliquota=Decimal("0.05"), valor=Decimal("0.03"))
        mun = reforma.Parcela(aliquota=Decimal("0.05"), valor=Decimal("0.02"))
        cbs = reforma.Parcela(aliquota=Decimal("10.40"), valor=Decimal("5.20"))
        entregas = tuple(
            replace(
                entrega,
                ibscbs=replace(
                    entrega.ibscbs,
                    valores=replace(entrega.ibscbs.valores, ibs_uf=uf, ibs_mun=mun, cbs=cbs),
                ),
            )
            for entrega in dados().entregas
        )
        de_2027 = dados(
            data_emissao=datetime(2027, 3, 1, 0, 0, tzinfo=FUSO),
            valor_total_dfe=Decimal("110.50"),
            entregas=entregas,
        )
        validar_regras(de_2027)
        with pytest.raises(ValueError, match="rejeição 365"):
            validar_regras(replace(de_2027, valor_total_dfe=Decimal("100.00")))
        vespera = replace(de_2027, data_emissao=datetime(2027, 2, 28, 23, 59, tzinfo=FUSO))
        validar_regras(replace(vespera, valor_total_dfe=Decimal("100.00")))
        with pytest.raises(ValueError, match="rejeição 365"):
            validar_regras(vespera)

    def test_emissao_sem_fuso_e_hora_de_brasilia(self) -> None:
        assert validar_regras(dados(data_emissao=datetime(2026, 11, 26, 12, 0))).modelo == "57"


class TestValidarXsd:
    def test_xml_malformado(self) -> None:
        with pytest.raises(ErroCTeSimp, match="XML malformado"):
            validar(b"<CTeSimp")

    def test_fora_do_xsd_do_documento(self) -> None:
        with pytest.raises(ErroCTeSimp, match="leiaute do CT-e Simplificado"):
            validar(f'<CTeSimp xmlns="{NS}"/>'.encode())

    def _assinado_com(self, certificado, mudar) -> bytes:
        raiz = etree.fromstring(gerar_assinado(dados(), certificado))
        mudar(raiz.find(f"{{{NS}}}infCte/{{{NS}}}infModal"))
        return etree.tostring(raiz)

    def test_versao_do_modal(self, certificado) -> None:
        xml = self._assinado_com(certificado, lambda m: m.set("versaoModal", "4.01"))
        with pytest.raises(ErroCTeSimp, match="versão do modal"):
            validar(xml)

    def test_modal_fora_do_tmodtranspsimp(self, certificado) -> None:
        def trocar(modal: etree._Element) -> None:
            modal[0].tag = f"{{{NS}}}ferrov"

        with pytest.raises(ErroCTeSimp, match="modal não suportado no CT-e Simplificado: ferrov"):
            validar(self._assinado_com(certificado, trocar))

    def test_modal_fora_do_xsd_do_modal(self, certificado) -> None:
        def estragar(modal: etree._Element) -> None:
            modal[0][0].text = "X"

        with pytest.raises(ErroCTeSimp, match="modal rodoviário do CT-e Simplificado"):
            validar(self._assinado_com(certificado, estragar))


# --------------------------------------------------------------------------------------- regras locais


def _tomador(**extra) -> Pessoa:
    return replace(dados().tomador, **extra)


def _endereco_tomador(**extra) -> Endereco:
    return replace(dados().tomador.endereco, **extra)


RECUSAS = {
    "ambiente": (lambda: dados(ambiente="3"), "ambiente do CT-e precisa ser"),
    "247 uf da chave": (lambda: dados(chave=chave_cte(c_uf="53")), "rejeição 247"),
    "587 offline sem dhCont": (
        lambda: dados(chave=chave_cte(tp_emis="2"), tipo_emissao="2"),
        "rejeição 587",
    ),
    "670 série reservada": (
        lambda: dados(serie=890, chave=chave_cte(serie=890)),
        "rejeição 670",
    ),
    "sem entregas": (lambda: dados(entregas=()), "de 1 a 990 entregas"),
    "991 entregas": (lambda: dados(entregas=(_entrega(),) * 991), "de 1 a 990 entregas"),
    "tpServ": (lambda: dados(tipo_servico="3"), "tipo de serviço"),
    "tpCTe": (lambda: dados(tipo_cte="0"), "tpCTe"),
    "substituição no tipo 5": (
        lambda: dados(substituicao=Substituicao(chave=chave_cte(numero=9))),
        "só no tpCTe 6",
    ),
    "940 svc no tipo 6": (
        lambda: dados(
            tipo_cte="6",
            chave=chave_cte(tp_emis="7"),
            tipo_emissao="7",
            substituicao=Substituicao(chave=chave_cte(numero=9)),
        ),
        "rejeição 940",
    ),
    "503 tipo 6 off-line": (
        lambda: dados(
            tipo_cte="6",
            chave=chave_cte(tp_emis="2"),
            tipo_emissao="2",
            dh_cont=datetime(2026, 11, 26, 11, 0, tzinfo=FUSO),
            justificativa="AUTORIZADOR FORA DO AR NO MOMENTO",
        ),
        "rejeição 503",
    ),
    "505 sem grupo": (lambda: dados(tipo_cte="6"), "rejeição 505"),
    "847 chave substituída": (
        lambda: dados(tipo_cte="6", substituicao=Substituicao(chave=chave_nfe(1))),
        "rejeição 847",
    ),
    "510 outro emitente": (
        lambda: dados(tipo_cte="6", substituicao=Substituicao(chave=CHAVE_ANTERIOR)),
        "rejeição 510",
    ),
    "modal 04": (lambda: dados(modal="04"), "modal '04' inválido"),
    "vCarga": (
        lambda: dados(carga=replace(dados().carga, valor=None)),
        "vCarga",
    ),
    "rodoviário com grupo": (
        lambda: dados(
            modal_dados=modais.Aereo(
                data_prevista=date(2026, 11, 28),
                dimensao=None,
                manuseio=(),
                classe_tarifa="G",
                valor_tarifa=Decimal(1),
            )
        ),
        "leva só o rntrc",
    ),
    "rodoviário sem rntrc": (lambda: dados(rntrc=None), "exige RNTRC"),
    "aéreo com rntrc": (lambda: dados(modal="02"), "rntrc é do modal rodoviário"),
    "aéreo sem grupo": (lambda: dados(modal="02", rntrc=None), "exige o grupo aereo"),
    "aéreo com grupo do aquaviário": (
        lambda: dados(
            modal="02",
            rntrc=None,
            modal_dados=modais.Aquaviario(
                valor_prestacao=Decimal(1),
                afrmm=Decimal(0),
                navio="N",
                direcao="N",
                irin="I",
            ),
        ),
        "exige o grupo aereo",
    ),
    "712 emitente": (
        lambda: dados(
            emitente=replace(
                dados().emitente,
                endereco=replace(dados().emitente.endereco, municipio_ibge="5300108"),
            )
        ),
        "rejeição 712",
    ),
    "713 emitente inexistente": (
        lambda: dados(
            emitente=replace(
                dados().emitente,
                endereco=replace(dados().emitente.endereco, municipio_ibge="5299999"),
            )
        ),
        "rejeição 713",
    ),
    "456 início": (
        lambda: dados(entregas=(_entrega(inicio=Municipio("5300108", "BRASILIA")),)),
        r"rejeição 456.*\[nItem: 1\]",
    ),
    "541 início inexistente": (
        lambda: dados(entregas=(_entrega(), _entrega(inicio=Municipio("5299999", "X")))),
        r"rejeição 541.*\[nItem: 2\]",
    ),
    "414 término": (
        lambda: dados(entregas=(_entrega(fim=Municipio("5208707", "GOIANIA")),)),
        "rejeição 414",
    ),
    "542 término inexistente": (
        lambda: dados(entregas=(_entrega(fim=Municipio("5399999", "X")),)),
        "rejeição 542",
    ),
    "676 cfop": (lambda: dados(cfop="6101"), "rejeição 676"),
    "954 5932 indevido": (lambda: dados(cfop="6932"), "rejeição 954"),
    "938 homologação": (lambda: dados(tomador=_tomador(nome="TOMADOR")), "rejeição 938"),
    "um documento": (lambda: dados(tomador=_tomador(cpf=CPF)), "exatamente um documento"),
    "444 cnpj": (lambda: dados(tomador=_tomador(cnpj="11444777000100")), "rejeição 444"),
    "445 cpf": (lambda: dados(tomador=_tomador(cnpj=None, cpf="11144477700")), "rejeição 445"),
    "xFant": (lambda: dados(tomador=_tomador(nome_fantasia="FANTASIA")), "nome fantasia"),
    "447 município": (
        lambda: dados(tomador=_tomador(endereco=_endereco_tomador(municipio_ibge="5208707"))),
        "rejeição 447",
    ),
    "536 inexistente": (
        lambda: dados(tomador=_tomador(endereco=_endereco_tomador(municipio_ibge="5399999"))),
        "rejeição 536",
    ),
    "481 contribuinte isento": (lambda: dados(tomador=_tomador(ie="ISENTO")), "rejeição 481"),
    "481 contribuinte sem IE": (lambda: dados(tomador=_tomador(ie=None)), "rejeição 481"),
    "482 isento com IE": (lambda: dados(ind_ie_tomador="2"), "rejeição 482"),
    "617 UF sem isento": (
        lambda: dados(
            ind_ie_tomador="2",
            tomador=_tomador(
                ie="ISENTO",
                endereco=_endereco_tomador(municipio_ibge="5208707", municipio="GOIANIA", uf="GO"),
            ),
        ),
        "rejeição 617",
    ),
    "251 suframa": (lambda: dados(tomador=_tomador(inscricao_suframa="123456789")), "rejeição 251"),
    "251 amapá fora de Macapá e Santana": (
        lambda: dados(
            tomador=_tomador(
                inscricao_suframa="123456789",
                endereco=_endereco_tomador(municipio_ibge="1600055", municipio="SERRA", uf="AP"),
            )
        ),
        "rejeição 251",
    ),
    "nfe e docAnt na mesma entrega": (
        lambda: dados(
            entregas=(_entrega(documentos_anteriores=(DocumentoAnterior(CHAVE_ANTERIOR, "1"),)),)
        ),
        "não os dois",
    ),
    "941 normal sem nfe": (
        lambda: dados(entregas=(_entrega(), _entrega(documentos_nfe=()))),
        r"rejeição 941.*\[nItem: 2\]",
    ),
    "942 subcontratação sem docAnt": (
        lambda: dados(tipo_servico="1"),
        "rejeição 942",
    ),
    "527 nfe duplicada entre itens": (
        lambda: dados(entregas=(_entrega(0), _entrega(0))),
        r"rejeição 527.*\[nItem: 2\]",
    ),
    "843 nfe inválida": (
        lambda: dados(entregas=(_entrega(documentos_nfe=(DocumentoNFe(chave=chave_cte()),)),)),
        "rejeição 843",
    ),
    "943 nfe antiga": (
        lambda: dados(
            entregas=(
                _entrega(
                    documentos_nfe=(
                        DocumentoNFe(
                            chave=montar_chave(
                                c_uf="52",
                                aamm="2604",
                                cnpj=CNPJ,
                                modelo="55",
                                serie="1",
                                numero="1",
                                tp_emis="1",
                                c_nf="87654321",
                            )
                        ),
                    )
                ),
            )
        ),
        "rejeição 943",
    ),
    "543 docAnt duplicado": (
        lambda: _subcontratacao(
            DocumentoAnterior(CHAVE_ANTERIOR, "1"), DocumentoAnterior(CHAVE_ANTERIOR, "1")
        ),
        "rejeição 543",
    ),
    "844 docAnt inválido": (
        lambda: _subcontratacao(DocumentoAnterior(chave_nfe(1), "1")),
        "rejeição 844",
    ),
    "944 tomador de outro CNPJ": (
        lambda: _subcontratacao(DocumentoAnterior(chave_cte(numero=8), "1")),
        "rejeição 944",
    ),
    "945 docAnt antigo": (
        lambda: _subcontratacao(
            DocumentoAnterior(
                montar_chave(
                    c_uf="53",
                    aamm="2601",
                    cnpj=CNPJ_DESTINATARIO,
                    modelo="57",
                    serie="1",
                    numero="7",
                    tp_emis="1",
                    c_nf="11112222",
                ),
                "1",
            )
        ),
        "rejeição 945",
    ),
    "946 parcial sem nfe": (
        lambda: _subcontratacao(DocumentoAnterior(CHAVE_ANTERIOR, "2")),
        "rejeição 946",
    ),
    "947 total com nfe": (
        lambda: _subcontratacao(DocumentoAnterior(CHAVE_ANTERIOR, "1", (chave_nfe(1),))),
        "rejeição 947",
    ),
    "948 nfe parcial duplicada": (
        lambda: dados(
            tipo_servico="1",
            entregas=(
                _entrega(
                    documentos_nfe=(),
                    documentos_anteriores=(
                        DocumentoAnterior(CHAVE_ANTERIOR, "2", (chave_nfe(1),)),
                    ),
                ),
                _entrega(
                    documentos_nfe=(),
                    documentos_anteriores=(
                        DocumentoAnterior(chave_cte_tomador(8), "2", (chave_nfe(1),)),
                    ),
                ),
            ),
        ),
        r"rejeição 948.*\[nItem: 2\]",
    ),
    "949 nfe parcial inválida": (
        lambda: _subcontratacao(DocumentoAnterior(CHAVE_ANTERIOR, "2", (CHAVE_ANTERIOR,))),
        "rejeição 949",
    ),
    "950 nfe parcial antiga": (
        lambda: _subcontratacao(
            DocumentoAnterior(
                CHAVE_ANTERIOR,
                "2",
                (
                    montar_chave(
                        c_uf="52",
                        aamm="2501",
                        cnpj=CNPJ,
                        modelo="55",
                        serie="1",
                        numero="1",
                        tp_emis="1",
                        c_nf="87654321",
                    ),
                ),
            )
        ),
        "rejeição 950",
    ),
    "650 teto": (lambda: dados(valor_total=Decimal("10000000.00")), "rejeição 650"),
    "675 icms": (
        lambda: dados(icms=replace(dados().icms, valor=Decimal("13.00"))),
        "rejeição 675",
    ),
    "partilha em prestação a contribuinte": (
        lambda: dados(
            icms_uf_fim=IcmsUFFim(
                base=Decimal(1),
                percentual_fcp=Decimal(0),
                aliquota_interna=Decimal(1),
                aliquota_interestadual=Decimal(1),
                valor_fcp=Decimal(0),
                valor_uf_fim=Decimal(0),
                valor_uf_inicio=Decimal(0),
            )
        ),
        "ICMSUFFim",
    ),
    "partilha em prestação interna": (
        lambda: dados(
            uf_fim="GO",
            cfop="5353",
            ind_ie_tomador="9",
            entregas=(_entrega(fim=Municipio("5208707", "GOIANIA")),),
            icms_uf_fim=IcmsUFFim(
                base=Decimal(1),
                percentual_fcp=Decimal(0),
                aliquota_interna=Decimal(1),
                aliquota_interestadual=Decimal(1),
                valor_fcp=Decimal(0),
                valor_uf_fim=Decimal(0),
                valor_uf_inicio=Decimal(0),
            ),
        ),
        "ICMSUFFim",
    ),
    "1054 líquido": (lambda: dados(valor_liquido=Decimal("90.00")), "rejeição 1054"),
    "ibs/cbs do item": (
        lambda: dados(
            entregas=(
                _entrega(0),
                _entrega(
                    1,
                    ibscbs=replace(
                        dados().entregas[0].ibscbs,
                        valores=replace(
                            dados().entregas[0].ibscbs.valores, valor_ibs=Decimal("0.07")
                        ),
                    ),
                ),
            )
        ),
        r"rejeição 317.*\[nItem: 2\]",
    ),
    "regime do item": (
        lambda: dados(emitente=replace(dados().emitente, crt="4")),
        r"rejeição 1107.*\[nItem: 1\]",
    ),
    "regime sem ibs/cbs": (
        lambda: dados(
            emitente=replace(dados().emitente, crt="4", regime_ibscbs="1"),
            entregas=(_entrega(ibscbs=None),),
            valor_total=Decimal("50.00"),
            valor_receber=Decimal("50.00"),
            valor_total_dfe=None,
        ),
        "rejeição 1092",
    ),
    "1055 doação ao próprio emitente": (
        lambda: dados(
            tomador=_tomador(cnpj=CNPJ),
            entregas=(_entrega(ibscbs=replace(dados().entregas[0].ibscbs, doacao=True)),),
            valor_total=Decimal("50.00"),
            valor_receber=Decimal("50.00"),
            valor_total_dfe=Decimal("50.00"),
        ),
        "rejeição 1055",
    ),
    "360 sem vTotDFe": (lambda: dados(valor_total_dfe=None), "rejeição 360"),
    "365 vTotDFe": (lambda: dados(valor_total_dfe=Decimal("100.01")), "rejeição 365"),
    "531 a receber": (
        lambda: dados(
            entregas=(_entrega(0, ibscbs=None), _entrega(1, ibscbs=None)),
            valor_total_dfe=None,
            valor_receber=Decimal("100.01"),
        ),
        "rejeição 531",
    ),
    "828 autorizado é o tomador": (
        lambda: dados(autorizados_xml=(CNPJ_DESTINATARIO,)),
        "rejeição 828",
    ),
    "telefone do responsável técnico": (
        lambda: dados(
            responsavel_tecnico=ResponsavelTecnico(CNPJ, "C", "c@x.invalido", "6232221111999")
        ),
        "item 226",
    ),
    "836 responsável técnico": (
        lambda: dados(
            responsavel_tecnico=ResponsavelTecnico(
                "11222333000100", "C", "c@x.invalido", "6232221111"
            )
        ),
        "rejeição 836",
    ),
}


def chave_cte_tomador(numero: int) -> str:
    """CT-e anterior emitido pelo tomador (mesmo CNPJ base: regra 944)."""
    return montar_chave(
        c_uf="53",
        aamm="2611",
        cnpj=CNPJ_DESTINATARIO,
        modelo="57",
        serie="1",
        numero=str(numero),
        tp_emis="1",
        c_nf="11112222",
    )


@pytest.mark.parametrize("caso", sorted(RECUSAS))
def test_regra_recusa_com_o_codigo(caso: str) -> None:
    montar, mensagem = RECUSAS[caso]
    with pytest.raises(ValueError, match=mensagem):
        validar_regras(montar())


class TestAceites:
    """Contraprova das regras: a fronteira do lado aceito passa."""

    def test_subcontratacao_parcial_com_nfe(self) -> None:
        chave = validar_regras(
            _subcontratacao(DocumentoAnterior(CHAVE_ANTERIOR, "2", (chave_nfe(1),)))
        )
        assert chave.numero_int == 1
        xml = gerar(_subcontratacao(DocumentoAnterior(CHAVE_ANTERIOR, "2", (chave_nfe(1),))))
        assert _texto(xml, "infCte/det/infDocAnt/infNFeTranspParcial/chNFe") == chave_nfe(1)

    def test_tomador_cpf_e_cte_anterior_emitido_pelo_cpf(self) -> None:
        anterior = montar_chave(
            c_uf="53",
            aamm="2611",
            cnpj=CPF.rjust(14, "0"),
            modelo="57",
            serie="1",
            numero="7",
            tp_emis="1",
            c_nf="11112222",
        )
        caso = _subcontratacao(DocumentoAnterior(anterior, "1"))
        caso = replace(caso, tomador=_tomador(cnpj=None, cpf=CPF, ie=None), ind_ie_tomador="9")
        validar_regras(caso)
        with pytest.raises(ValueError, match="rejeição 944"):
            validar_regras(replace(caso, tomador=_tomador(cnpj=None, cpf="52998224725", ie=None)))

    def test_isento_em_uf_que_aceita(self) -> None:
        validar_regras(dados(ind_ie_tomador="2", tomador=_tomador(ie="ISENTO")))

    @pytest.mark.parametrize(
        ("uf", "municipio"), [("AM", "1302603"), ("AP", "1600303"), ("AP", "1600600")]
    )
    def test_suframa_nas_areas_da_regra_251(self, uf, municipio) -> None:
        tomador = _tomador(
            inscricao_suframa="123456789",
            endereco=_endereco_tomador(municipio_ibge=municipio, municipio="X", uf=uf),
        )
        validar_regras(
            dados(
                tomador=tomador,
                uf_fim=uf,
                cfop="6353",
                entregas=(_entrega(fim=Municipio(municipio, "X")),),
                valor_total=Decimal("50.00"),
                valor_receber=Decimal("50.00"),
                valor_total_dfe=Decimal("50.00"),
            )
        )

    def test_nfe_de_seis_meses_ainda_vale(self) -> None:
        recente = montar_chave(
            c_uf="52",
            aamm="2605",
            cnpj=CNPJ,
            modelo="55",
            serie="1",
            numero="1",
            tp_emis="1",
            c_nf="87654321",
        )
        validar_regras(dados(entregas=(_entrega(documentos_nfe=(DocumentoNFe(chave=recente),)),)))

    def test_papel_do_tomador_vai_no_toma(self) -> None:
        xml = gerar(dados(papel_tomador=PapelTomador.OUTROS))
        assert _texto(xml, "infCte/toma/toma") == "4"

    def test_liquido_igual_a_soma(self) -> None:
        validar_regras(
            dados(
                valor_liquido=Decimal("45.00"),
                entregas=(_entrega(0, valor_liquido=Decimal("45.00")), _entrega(1)),
            )
        )
