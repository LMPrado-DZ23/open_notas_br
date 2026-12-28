"""Do pedido do contrato v2 (`app/contrato_v2/nfse.py`) para a DPS, e o que se confere antes do certificado e do número.

A tradução é mecânica: cada tag vai para o campo dela, centavos viram reais e partes por milhão viram percentual, sem
arredondar nem completar nada. A configuração fiscal entra só com o ambiente e a série; nenhum dado dela preenche o que o
pedido não trouxe.

O pedido fica em `Invoice.payload["dps"]`: é dele que a emissão e a substituição montam a DPS.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from functools import cache
from typing import Any

from lxml import etree

from app.contrato_v2.nfse import (
    AtvEventoIn,
    ComExtIn,
    ConteudoNfseV2In,
    DestinatarioNfseIn,
    DocAjusteBCIn,
    EmitenteNfseIn,
    EnderecoNfseIn,
    EndEventoIn,
    IbsCbsNfseIn,
    ImovelNfseIn,
    InfDpsIn,
    ObraNfseIn,
    PessoaNfseIn,
    TribNfseIn,
    VAjusteBCIn,
)
from app.contrato_v2.tipos import MILHAO, arredonda_par
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.schemas import raiz_schemas
from app.core.xml_seguro import parser_endurecido
from app.db.models.tenant import TenantFiscalConfig
from app.nfse import regime as regimes
from app.nfse.constants import FUSO_BR, VersaoLeiaute
from app.nfse.dps import (
    VER_APLIC_PADRAO,
    AjusteBC,
    AjusteLocacaoImovel,
    AtividadeEvento,
    BemMovel,
    BeneficioMunicipal,
    CobrancaCondominio,
    ComercioExterior,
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
    ErroRegraDps,
    ExigibilidadeSuspensa,
    Ibscbs,
    Imovel,
    InfoComplementares,
    LocacaoImovel,
    Obra,
    PisCofins,
    Prestador,
    Tomador,
    Tributacao,
    TributosFederais,
    UnidadeImobiliaria,
    dps_para_bytes,
)
from app.nfse.leiaute import perfil
from app.nfse.schemas import EmissaoIn, SubstituicaoIn
from notasbr.cadastros import cnpj_valido, cpf_valido

CHAVE = "dps"


class EmissaoDoPedidoIn(EmissaoIn):
    """`EmissaoIn` de uma fatura cuja DPS sai do pedido v2. Os campos de negócio são os do pedido, para a fatura."""

    dps: ConteudoNfseV2In

    def desconto(self) -> Decimal:
        return _desconto(self.dps)


class SubstituicaoDoPedidoIn(SubstituicaoIn):
    """`SubstituicaoIn` de uma substituta cuja DPS sai do pedido v2."""

    dps: ConteudoNfseV2In

    def desconto(self) -> Decimal:
        return _desconto(self.dps)


def do_payload(payload: dict[str, Any] | None) -> ConteudoNfseV2In | None:
    """O pedido v2 gravado na fatura; `None` quando a DPS dela sai da configuração fiscal."""
    gravado = (payload or {}).get(CHAVE)
    return None if gravado is None else ConteudoNfseV2In.model_validate(gravado)


def campos_da_fatura(conteudo: ConteudoNfseV2In) -> dict[str, Any]:
    """Os campos que a fatura guarda em coluna, tirados do pedido."""
    documento = conteudo.documento
    # Na importação emitida pelo tomador (`tpEmit` 2), o tomador é o `emitente`.
    toma: Any = documento.toma
    tomador_documento = (toma.CNPJ or toma.CPF) if toma else None
    if documento.tpEmit == "2":
        toma, tomador_documento = conteudo.emitente, conteudo.emitente.CNPJ
    return {
        "dps": conteudo,
        "valor": _reais(documento.valores.vServPrest.vServ_cents),
        "descricao": documento.serv.cServ.xDescServ,
        "data_competencia": documento.dCompet,
        "tomador_documento": tomador_documento,
        "tomador_nome": toma.xNome[:200] if toma and toma.xNome else None,
    }


def _desconto(conteudo: ConteudoNfseV2In) -> Decimal:
    """O desconto incondicionado, que sai da base do serviço na apuração."""
    descontos = conteudo.documento.valores.vDescCondIncond
    return Decimal((descontos.vDescIncond_cents if descontos else None) or 0).scaleb(-2)


def emissao_em(conteudo: ConteudoNfseV2In, agora: datetime) -> datetime:
    """`dhEmi`, no horário de Brasília: o do pedido ou, sem ele, agora."""
    return (conteudo.dhEmi or agora).astimezone(FUSO_BR)


def quem_emite(payload: dict[str, Any] | None) -> str:
    """O `tpEmit` da NFS-e pelo que a fatura guarda. Só o pedido v2 nacional o traz: as demais são do prestador."""
    documento = ((payload or {}).get(CHAVE) or {}).get("documento") or {}
    return str(documento.get("tpEmit") or "1")


def regime(conteudo: ConteudoNfseV2In) -> regimes.Regime:
    return regimes.Regime.de_op_simp_nac(conteudo.emitente.regTrib.opSimpNac)


# ------------------------------------------------------------------------------------------- conferência


def conferir(
    conteudo: ConteudoNfseV2In,
    config: TenantFiscalConfig,
    *,
    agora: datetime,
    versao: VersaoLeiaute,
) -> None:
    """Tudo o que se decide sem certificado, número nem rede, com o código do catálogo.

    `opSimpNac` é do pedido (o cliente declara o regime da competência). Se o cadastro sabe o regime daquela data e ele
    é outro, um dos dois está errado: a nota não sai.
    """
    emissao = emissao_em(conteudo, agora)
    if emissao > agora:
        # Linha 158 do Anexo I v1.02.
        raise _regra("E0008", "dhEmi", "a data e hora de emissão não pode ser posterior à do envio")
    if conteudo.documento.cLocEmi != config.municipio_ibge:
        raise _regra("E0042", "cLocEmi", "o município emissor tem de ser o da NFS-e substituída")
    competencia = conteudo.documento.dCompet
    cadastrado = regimes.conhecido(config, competencia, agora.date())
    declarado = regime(conteudo)
    if cadastrado is not None and cadastrado != declarado:
        raise _regra(
            "E0160",
            "opSimpNac",
            f"o pedido declara opSimpNac {declarado.op_simp_nac} e o cadastro do tenant diz {cadastrado.op_simp_nac} em "
            f"{competencia.isoformat()}; corrija o pedido ou o regime em PUT /v1/me/config-fiscal",
        )
    _conferir_digitos(conteudo)
    _conferir_piscofins(conteudo.documento.valores.trib)
    try:
        dps = dps_para_bytes(
            montar(conteudo, config, numero_dps=1, enviada_em=agora, versao_leiaute=versao)
        )
    except ErroRegraDps as exc:
        raise _regra(exc.regra, exc.campo, str(exc)) from exc
    except ErroDps as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    _conferir_no_xsd(dps, versao)


@cache
def _schema_da_dps(versao: VersaoLeiaute) -> etree.XMLSchema:
    regra = perfil(versao)
    caminho = raiz_schemas() / regra.pasta_schemas / regra.xsd("DPS")
    return etree.XMLSchema(etree.parse(str(caminho), parser_endurecido()))


def _conferir_no_xsd(dps: bytes, versao: VersaoLeiaute) -> None:
    """A DPS montada no XSD da versão, antes do número: domínio, padrão e faixa que o modelo do pedido não confere.

    A recusa diz a tag e a faceta, sem o valor, que pode ser nome de pessoa.
    """
    if detalhes := fora_do_xsd(dps, versao):
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe="a DPS montada do pedido não valida no XSD da versão; veja `detalhes`",
            detalhes=detalhes,
        )


def fora_do_xsd(dps: bytes, versao: VersaoLeiaute) -> list[dict[str, str]]:
    """O que a DPS tem fora do XSD da versão, uma entrada por erro com a tag e a faceta."""
    schema = _schema_da_dps(versao)
    schema.validate(etree.fromstring(dps, parser_endurecido()))
    detalhes = []
    for erro in schema.error_log:
        achado = re.search(r"Element '\{[^}]*\}(\w+)'(?:: \[facet '(\w+)'\])?", erro.message)
        tag, faceta = (achado.group(1), achado.group(2)) if achado else ("DPS", None)
        motivo = f"{tag} fora do tipo do leiaute {versao.value}" + (
            f" ({faceta})" if faceta else ""
        )
        detalhes.append({"regra": "XSD", "tag": tag, "motivo": motivo})
    return detalhes


def _regra(codigo: str, tag: str, motivo: str) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.REGRA_LEIAUTE,
        detalhe=motivo,
        detalhes=[{"regra": codigo, "tag": tag, "motivo": motivo}],
    )


def _conferir_digitos(conteudo: ConteudoNfseV2In) -> None:
    """Dígito verificador de CNPJ e CPF: linhas 207, 260, 266, 305, 307, 330 e 336."""
    documento = conteudo.documento
    detalhes = []
    if not cnpj_valido(conteudo.emitente.CNPJ):
        regra_ = {"2": "E0188", "3": "E0248"}.get(documento.tpEmit, "E0080")
        detalhes.append({"regra": regra_, "tag": "emitente.CNPJ"})
    for papel, pessoa, do_cnpj, do_cpf in (
        ("toma", documento.toma, "E0188", "E0206"),
        ("dest", documento.dest, "E0911", "E0913"),
        ("interm", documento.interm, "E0248", "E0266"),
    ):
        if pessoa is None:
            continue
        if pessoa.CNPJ is not None and not cnpj_valido(pessoa.CNPJ):
            detalhes.append({"regra": do_cnpj, "tag": f"{papel}.CNPJ"})
        if pessoa.CPF is not None and not cpf_valido(pessoa.CPF):
            detalhes.append({"regra": do_cpf, "tag": f"{papel}.CPF"})
    if detalhes:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe="CNPJ ou CPF com dígito verificador inválido; veja `detalhes`",
            detalhes=detalhes,
        )


def _conferir_piscofins(trib: TribNfseIn) -> None:
    """E0694 e E0696 (linhas 585 e 586): com a alíquota, o valor é a base vezes ela, em centavos.

    As linhas não dizem o arredondamento: no empate, os dois centavos vizinhos são aceitos, e `esperado` é o da NBR 5891.
    """
    pis = trib.tribFed.piscofins if trib.tribFed is not None else None
    if pis is None:
        return
    detalhes = []
    for regra_, tag, aliquota, valor in (
        ("E0694", "vPis", pis.pAliqPis_ppm, pis.vPis_cents),
        ("E0696", "vCofins", pis.pAliqCofins_ppm, pis.vCofins_cents),
    ):
        if aliquota is None:
            continue
        produto = Decimal((pis.vBCPisCofins_cents or 0) * aliquota) / MILHAO
        esperado = arredonda_par(produto)
        empate = produto % 1 == Decimal("0.5")
        vizinho = valor is not None and abs(valor - produto) == Decimal("0.5")
        if valor != esperado and not (empate and vizinho):
            detalhes.append({"regra": regra_, "tag": tag, "esperado": esperado, "recebido": valor})
    if detalhes:
        raise ErroDeCliente(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            detalhe=f"{len(detalhes)} divergência(s); veja `detalhes`",
            detalhes=detalhes,
        )


# ------------------------------------------------------------------------------------------- tradução


def _reais(centavos: int | None) -> Any:
    return None if centavos is None else Decimal(centavos).scaleb(-2)


def _percentual(ppm: int | None) -> Any:
    return None if ppm is None else Decimal(ppm).scaleb(-4)


def montar(
    conteudo: ConteudoNfseV2In,
    config: TenantFiscalConfig,
    *,
    numero_dps: int,
    enviada_em: datetime,
    versao_leiaute: VersaoLeiaute | None,
) -> DpsInput:
    """A DPS do pedido, com o ambiente, a série e o número que são do emissor.

    `enviada_em` é o instante real do envio, que decide a estrutura; `dhEmi` vem do pedido (`emissao_em`).
    """
    emitente, documento = conteudo.emitente, conteudo.documento
    servico, valores = documento.serv, documento.valores
    descontos = valores.vDescCondIncond
    info = servico.infoCompl
    return DpsInput(
        ambiente=config.ambiente,
        c_mun_emissor=documento.cLocEmi,
        serie=int(config.serie_dps or 1),
        n_dps=numero_dps,
        dh_emi=emissao_em(conteudo, enviada_em),
        enviada_em=enviada_em,
        d_compet=documento.dCompet,
        tp_emit=documento.tpEmit,
        op_simp_nac_de_quem_emite=emitente.regTrib.opSimpNac,
        c_motivo_emis_ti=documento.cMotivoEmisTI,
        prestador=_prestador(emitente, documento),
        tomador=_tomador_ou_intermediario(emitente, documento, "2", documento.toma),
        intermediario=_tomador_ou_intermediario(emitente, documento, "3", documento.interm),
        c_trib_nac=servico.cServ.cTribNac,
        c_trib_mun=servico.cServ.cTribMun,
        c_nbs=servico.cServ.cNBS,
        c_int_contrib=servico.cServ.cIntContrib,
        x_desc_serv=servico.cServ.xDescServ,
        c_loc_prestacao=servico.locPrest.cLocPrestacao,
        c_pais_prestacao=servico.locPrest.cPaisPrestacao,
        comercio_exterior=_comex(servico.comExt),
        obra=_obra(servico.obra),
        atv_evento=_evento(servico.atvEvento),
        info_compl=None
        if info is None
        else InfoComplementares(
            id_doc_tec=info.idDocTec,
            doc_ref=info.docRef,
            x_ped=info.xPed,
            itens_ped=info.gItemPed.xItemPed if info.gItemPed else [],
            x_inf_comp=info.xInfComp,
        ),
        valor=_reais(valores.vServPrest.vServ_cents),
        v_desc_incond=_reais(descontos.vDescIncond_cents) if descontos else None,
        v_desc_cond=_reais(descontos.vDescCond_cents) if descontos else None,
        ajuste_bc=_ajuste(valores.vAjusteBC),
        tributacao=_tributacao(valores.trib),
        ibscbs=_ibscbs(documento),
        ver_aplic=VER_APLIC_PADRAO,
        versao_leiaute=versao_leiaute,
    )


def _prestador(emitente: EmitenteNfseIn, documento: InfDpsIn) -> Prestador:
    """`prest`: o emitente ou, na importação de serviço, o prestador do exterior.

    O do exterior não está no cadastro do Simples (E0160, linha 247: `opSimpNac` 1) e não tem regime especial quando
    quem emite é o tomador ou o intermediário (E0179, linha 258).
    """
    fora = documento.prest
    prestador = Prestador(documento="")
    if documento.tpEmit == "1":
        prestador = Prestador(
            documento=emitente.CNPJ,
            op_simp_nac=emitente.regTrib.opSimpNac,
            reg_esp_trib=emitente.regTrib.regEspTrib,
            reg_ap_trib_sn=emitente.regTrib.regApTribSN,
            inscricao_municipal=emitente.IM,
            telefone=emitente.fone,
            email=emitente.email,
        )
    if fora is not None:
        prestador.nif, prestador.c_nao_nif = fora.NIF, fora.cNaoNIF
        prestador.nome, prestador.endereco = fora.xNome, _endereco(fora.end)
        prestador.telefone, prestador.email = fora.fone, fora.email
    return prestador


def _tomador_ou_intermediario(
    emitente: EmitenteNfseIn, documento: InfDpsIn, tp_emit: str, pessoa: PessoaNfseIn | None
) -> Tomador | None:
    """`toma` ou `interm`; o que emite a DPS (`tpEmit` igual a `tp_emit`) é o `emitente` e sai só com a inscrição."""
    if documento.tpEmit != tp_emit:
        return _pessoa(pessoa)
    if pessoa is not None:
        codigo, tag = ("E0225", "toma") if tp_emit == "2" else ("E0295", "interm")
        raise ErroRegraDps(
            codigo, tag, f"com tpEmit = {tp_emit} o {tag} é o `emitente` do pedido: não o informe"
        )
    return Tomador(
        nome="",
        documento=emitente.CNPJ,
        inscricao_municipal=emitente.IM,
        telefone=emitente.fone,
        email=emitente.email,
    )


def _endereco(end: EnderecoNfseIn | None) -> Endereco | EnderecoExterior | None:
    if end is None:
        return None
    if end.endExt is not None:
        return EnderecoExterior(
            codigo_pais=end.endExt.cPais,
            codigo_postal=end.endExt.cEndPost,
            cidade=end.endExt.xCidade,
            estado_provincia=end.endExt.xEstProvReg,
            logradouro=end.xLgr,
            numero=end.nro,
            bairro=end.xBairro,
            complemento=end.xCpl,
        )
    assert end.endNac is not None  # o modelo exige um dos dois
    return Endereco(
        codigo_municipio=end.endNac.cMun,
        uf=None,
        cep=end.endNac.CEP,
        logradouro=end.xLgr,
        numero=end.nro,
        bairro=end.xBairro,
        complemento=end.xCpl,
    )


def _pessoa(pessoa: PessoaNfseIn | DestinatarioNfseIn | None) -> Tomador | None:
    if pessoa is None:
        return None
    return Tomador(
        nome=pessoa.xNome or "",
        documento=pessoa.CNPJ or pessoa.CPF,
        nif=pessoa.NIF,
        c_nao_nif=pessoa.cNaoNIF,
        caepf=getattr(pessoa, "CAEPF", None),
        inscricao_municipal=getattr(pessoa, "IM", None),
        telefone=pessoa.fone,
        email=pessoa.email,
        endereco=_endereco(pessoa.end),
    )


def _comex(comex: ComExtIn | None) -> ComercioExterior | None:
    if comex is None:
        return None
    return ComercioExterior(
        md_prestacao=comex.mdPrestacao,
        vinc_prest=comex.vincPrest,
        tp_moeda=comex.tpMoeda,
        n_fatura=comex.nFatura,
        v_fatura=_reais(comex.vFatura_cents),
        mec_af_comex_prestador=comex.mecAFComexP,
        mec_af_comex_tomador=comex.mecAFComexT,
        mov_temp_bens=comex.movTempBens,
        n_duimp=comex.nDUIMP,
        n_due=comex.nDUE,
        mdic=comex.mdic,
        n_cont_cambio=comex.nContCambio,
    )


def _endereco_simples(end: EndEventoIn | None) -> EnderecoSimples | None:
    if end is None:
        return None
    return EnderecoSimples(
        logradouro=end.xLgr,
        numero=end.nro,
        bairro=end.xBairro,
        complemento=end.xCpl,
        cep=end.CEP,
        exterior=None
        if end.endExt is None
        else EnderecoExteriorSimples(
            codigo_postal=end.endExt.cEndPost,
            cidade=end.endExt.xCidade,
            estado_provincia=end.endExt.xEstProvReg,
        ),
    )


def _obra(obra: ObraNfseIn | None) -> Obra | None:
    if obra is None:
        return None
    return Obra(
        c_obra=obra.cObra,
        c_cib=obra.cCIB,
        endereco=_endereco_simples(obra.end),
        insc_imob_fisc=obra.inscImobFisc,
    )


def _evento(evento: AtvEventoIn | None) -> AtividadeEvento | None:
    if evento is None:
        return None
    return AtividadeEvento(
        nome=evento.xNome,
        dt_ini=evento.dtIni,
        dt_fim=evento.dtFim,
        c_mun=evento.cMun,
        id_atv_evt=evento.idAtvEvt,
        endereco=_endereco_simples(evento.end),
    )


def _tributacao(trib: TribNfseIn) -> Tributacao:
    municipal, federais, total = trib.tribMun, trib.tribFed, trib.totTrib
    pis = federais.piscofins if federais else None
    moeda = total.vTotTrib if total else None
    percentual = total.pTotTrib if total else None
    return Tributacao(
        trib_issqn=municipal.tribISSQN,
        tp_ret_issqn=municipal.tpRetISSQN,
        p_aliq=_percentual(municipal.pAliq_ppm),
        c_pais_result=municipal.cPaisResult,
        tp_imunidade=municipal.tpImunidade,
        exig_susp=None
        if municipal.exigSusp is None
        else ExigibilidadeSuspensa(municipal.exigSusp.tpSusp, municipal.exigSusp.nProcesso),
        bm=None
        if municipal.BM is None
        else BeneficioMunicipal(
            municipal.BM.nBM,
            _reais(municipal.BM.vRedBCBM_cents),
            _percentual(municipal.BM.pRedBCBM_ppm),
        ),
        federais=None
        if federais is None
        else TributosFederais(
            piscofins=None
            if pis is None
            else PisCofins(
                cst=pis.CST,
                v_bc=_reais(pis.vBCPisCofins_cents),
                p_aliq_pis=_percentual(pis.pAliqPis_ppm),
                p_aliq_cofins=_percentual(pis.pAliqCofins_ppm),
                v_pis=_reais(pis.vPis_cents),
                v_cofins=_reais(pis.vCofins_cents),
                tp_ret=pis.tpRetPisCofins,
            ),
            v_ret_cp=_reais(federais.vRetCP_cents),
            v_ret_irrf=_reais(federais.vRetIRRF_cents),
            v_ret_csll=_reais(federais.vRetCSLL_cents),
        ),
        ind_tot_trib=total.indTotTrib if total else None,
        v_tot_trib=None
        if moeda is None
        else (
            _reais(moeda.vTotTribFed_cents),
            _reais(moeda.vTotTribEst_cents),
            _reais(moeda.vTotTribMun_cents),
        ),
        p_tot_trib_fed=_percentual(percentual.pTotTribFed_ppm) if percentual else None,
        p_tot_trib_est=_percentual(percentual.pTotTribEst_ppm) if percentual else None,
        p_tot_trib_mun=_percentual(percentual.pTotTribMun_ppm) if percentual else None,
        p_tot_trib_sn=_percentual(total.pTotTribSN_ppm) if total else None,
    )


def _documento_do_ajuste(doc: DocAjusteBCIn) -> DocumentoAjusteBC:
    dfe, fiscal, outro = doc.dFeNacional, doc.docFiscalOutro, doc.docOutro
    return DocumentoAjusteBC(
        tp_ajuste=doc.tpAjusteBC,
        x_tp_ajuste=doc.xTpAjusteBC,
        v_tot_doc=_reais(doc.vTotDoc_cents),
        v_ajuste_aplic=_reais(doc.vAjusteAplic_cents),
        dt_emi_doc=doc.dtEmiDoc,
        dt_comp_doc=doc.dtCompDoc,
        dfe_nacional=None
        if dfe is None
        else DfeNacional(dfe.tipoChaveDFe, dfe.chaveDFe, dfe.xTipoChaveDFe),
        doc_fiscal_outro=None
        if fiscal is None
        else DocFiscalOutro(fiscal.cMunDocFiscal, fiscal.nDocFiscal, fiscal.xDocFiscal),
        doc_outro=None if outro is None else DocOutro(outro.nDoc, outro.xDoc),
        fornecedor=_pessoa(doc.fornec),
    )


def _ajuste(ajuste: VAjusteBCIn | None) -> AjusteBC | None:
    if ajuste is None:
        return None
    return AjusteBC(
        p_ajuste_issqn=_percentual(ajuste.pAjusteBCISSQN_ppm),
        v_ajuste_issqn=_reais(ajuste.vAjusteBCISSQN_cents),
        documentos=[_documento_do_ajuste(d) for d in ajuste.documentos.docAjusteBC]
        if ajuste.documentos
        else [],
        v_ajuste_ibscbs_comext=_reais(ajuste.vAjusteBCIBSCBSComExt_cents),
    )


def _imovel(imovel: ImovelNfseIn | None) -> Imovel | None:
    if imovel is None:
        return None
    loc = imovel.gLocacao
    return Imovel(
        c_mun=imovel.cMun,
        locacao=None
        if loc is None
        else LocacaoImovel(
            p_copropriedade=_percentual(loc.pCopropriedade_ppm),
            v_tot_oper=_reais(loc.vTotOper_cents),
            v_desc_incond_tot=_reais(loc.vDescIncondTot_cents),
            v_desc_cond_tot=_reais(loc.vDescCondTot_cents),
            d_venc_orig=loc.dVencOrig,
        ),
        unidades=[
            UnidadeImobiliaria(
                c_cib=unidade.cCIB,
                insc_imob_fisc=unidade.inscImobFisc,
                endereco=None
                if unidade.end is None
                else EnderecoImovel(
                    cep=unidade.end.CEP,
                    logradouro=unidade.end.xLgr,
                    numero=unidade.end.nro,
                    complemento=unidade.end.xCpl,
                    bairro=unidade.end.xBairro,
                ),
                ajustes=[
                    AjusteLocacaoImovel(
                        item.tpAjusteBCLocImoveis,
                        _reais(item.vAjusteBCLocImoveis_cents),
                        item.xTpAjusteBCLocImoveis,
                    )
                    for item in unidade.gAjusteBCLocImoveis
                ],
            )
            for unidade in imovel.gUnidImob
        ],
    )


def _condominios(ibs: IbsCbsNfseIn) -> Condominios | None:
    grupo = ibs.condominios
    if grupo is None:
        return None
    return Condominios(
        d_venc_orig=grupo.dVencOrig,
        cobrancas=[
            CobrancaCondominio(
                tp_cobranca=cobranca.tpCobranca,
                valor=_reais(cobranca.vCobranca_cents),
                descricao=cobranca.xTpCobranca,
                detalhes=[
                    DetalheCobrancaCondominio(
                        d.tpDetCobranca, _reais(d.vDetCobranca_cents), d.xTpDetCobranca
                    )
                    for d in cobranca.gDetCobranca
                ],
            )
            for cobranca in grupo.gCobranca
        ],
        descontos=[
            DescontoCondominio(d.tpDesconto, d.xTpDesconto, _reais(d.vDesconto_cents))
            for d in grupo.gDesconto
        ],
    )


def _ibscbs(documento: InfDpsIn) -> Ibscbs | None:
    ibs = documento.IBSCBS
    if ibs is None:
        if documento.dest is not None or documento.indDest == "1":
            raise ErroDps("outro destinatário (dest, indDest = 1) exige também o grupo IBSCBS")
        return None
    trib = ibs.valores.trib
    detalhe = trib.gIBSCBS
    regular = detalhe.gTribRegular if detalhe else None
    diferimento = detalhe.gDif if detalhe else None
    if documento.serv.cServ.cNBS is None:
        # Linha 382.
        raise ErroRegraDps("E0322", "cNBS", "o grupo IBSCBS exige um item da NBS na DPS")
    return Ibscbs(
        c_ind_op=ibs.cIndOp,
        c_class_trib=trib.cClassTrib,
        cst=trib.CST,
        c_nbs=documento.serv.cServ.cNBS,
        ind_dest=documento.indDest,
        destinatario=_pessoa(documento.dest),
        ind_final=ibs.indFinal,
        tp_oper=ibs.tpOper,
        tp_ente_gov=ibs.tpEnteGov,
        ref_nfse=ibs.gRefNFSe.refNFSe if ibs.gRefNFSe else [],
        c_cred_pres=detalhe.cCredPres if detalhe else None,
        trib_regular=(regular.CSTReg, regular.cClassTribReg) if regular else None,
        diferimento=(
            _percentual(diferimento.pDifUF_ppm),
            _percentual(diferimento.pDifMun_ppm),
            _percentual(diferimento.pDifCBS_ppm),
        )
        if diferimento
        else None,
        imovel=_imovel(ibs.imovel),
        bens_moveis=[
            BemMovel(b.cNCMBemMovel, b.xNCMBemMovel, b.qtdNCMBemMovel) for b in ibs.bensMoveis
        ],
        condominios=_condominios(ibs),
    )


def c_ind_op(conteudo: ConteudoNfseV2In) -> str | None:
    return conteudo.documento.IBSCBS.cIndOp if conteudo.documento.IBSCBS else None


__all__ = [
    "EmissaoDoPedidoIn",
    "SubstituicaoDoPedidoIn",
    "c_ind_op",
    "campos_da_fatura",
    "conferir",
    "do_payload",
    "emissao_em",
    "montar",
    "regime",
]
