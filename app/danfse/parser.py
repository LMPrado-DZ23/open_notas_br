"""Extração do DANFSe a partir do XML autorizado da NFS-e.

Estratégia deliberada: **busca por nome local com caminhos candidatos**, não por
caminho único. Motivo concreto:

1. O XML da NFS-e nacional tem `infNFSe` com grupos opcionais; o caminho exato de
   um campo pode variar com o leiaute (v1.01 vs NT 009).
2. A implementação de referência faz o mesmo: procura o campo em várias fontes
   (`addrSources.find(s => s.xLgr)`) em vez de fixar um caminho.
3. Fixar um único caminho falha em silêncio: o campo aparece vazio no PDF sem
   ninguém perceber. Aqui, o que não for encontrado entra em `ausentes` e é
   impresso como aviso no rodapé — falha visível, nunca silenciosa.

Os caminhos seguem o XSD oficial da NFS-e 1.01 nos dois leiautes em uso — o
anterior à NT 009 (`finNFSe`, `indDest`, `dest` e CST/cClassTrib dentro de `IBSCBS`
da DPS, deduções em `vDedRed`) e o da NT 009 (`finNFSe`, `indDest` e `dest` em
`infDPS`, ajuste da BC em `vAjusteBC`) — e são conferidos contra o gerador oficial
da Receita (`tests/test_danfse_oraculo_oficial.py`). Seguem **[A VALIDAR]** contra
uma nota autorizada real: as fixtures validam no XSD, mas são sintéticas.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from decimal import Decimal

from app.danfe.formatos import exigir_decimal, moeda
from app.danfse import localidades
from app.danfse.apresentacao import percentual
from app.danfse.model import (
    DanfseData,
    Pessoa,
    SimplesNacional,
    Totais,
    TributacaoFederal,
    TributacaoIbsCbs,
    TributacaoIssqn,
    TributosAproximados,
)
from app.tributario import incidencia
from notasbr.xml_util import local, parse_seguro, texto

#: `tpRetPisCofins` em que a NT 008 soma PIS e COFINS às contribuições retidas.
PIS_COFINS_RETIDOS = "1"

NS_NFSE = "http://www.sped.fazenda.gov.br/nfse"

#: Endereço da consulta pública que o QR code do DANFSe aponta (NT 008, item 2.4.3).
URL_CONSULTA_PUBLICA = "https://www.nfse.gov.br/ConsultaPublica/?tpc=1&chave="

_DPS = "infNFSe/DPS/infDPS"
_TRIB_MUN = f"{_DPS}/valores/trib/tribMun"
_TRIB_FED = f"{_DPS}/valores/trib/tribFed"
_SERV = f"{_DPS}/serv"


def _documento(*bases: str) -> tuple[str, ...]:
    return tuple(f"{base}/{tipo}" for base in bases for tipo in ("CNPJ", "CPF", "NIF"))


#: Caminhos candidatos por campo. A ordem é a de preferência.
CAMINHOS: dict[str, tuple[str, ...]] = {
    "numero": ("infNFSe/nNFSe", "NFSe/infNFSe/nNFSe"),
    "competencia": (f"{_DPS}/dCompet", "infNFSe/infDPS/dCompet"),
    "data_processamento": ("infNFSe/dhProc",),
    "numero_dps": (f"{_DPS}/nDPS", "infNFSe/infDPS/nDPS"),
    "serie_dps": (f"{_DPS}/serie", "infNFSe/infDPS/serie"),
    "data_emissao_dps": (f"{_DPS}/dhEmi", "infNFSe/infDPS/dhEmi"),
    "situacao": ("infNFSe/cStat",),
    # NT 009 em `infDPS`; no leiaute anterior, dentro de `infDPS/IBSCBS`.
    "finalidade": (f"{_DPS}/finNFSe", f"{_DPS}/IBSCBS/finNFSe"),
    "ambiente": ("infNFSe/ambGer", f"{_DPS}/tpAmb"),
    "municipio": ("infNFSe/cLocIncid",),
    "local_emissao": ("infNFSe/xLocEmi",),
    "tipo_ambiente": (f"{_DPS}/tpAmb",),
    "emitente": (f"{_DPS}/tpEmit",),
    # O emitente da NFS-e (`emit`) não tem NIF; o prestador da DPS pode ter.
    "prestador_doc": (
        "infNFSe/emit/CNPJ",
        "infNFSe/emit/CPF",
        *_documento(f"{_DPS}/prest"),
    ),
    "prestador_nome": ("infNFSe/emit/xNome", f"{_DPS}/prest/xNome"),
    "prestador_im": ("infNFSe/emit/IM", f"{_DPS}/prest/IM"),
    "prestador_telefone": ("infNFSe/emit/fone", f"{_DPS}/prest/fone"),
    "prestador_email": ("infNFSe/emit/email", f"{_DPS}/prest/email"),
    "prestador_opcao_simples": (f"{_DPS}/prest/regTrib/opSimpNac",),
    "prestador_regime_simples": (f"{_DPS}/prest/regTrib/regApTribSN",),
    "prestador_regime_simples_ibscbs": (f"{_DPS}/prest/regTrib/regApIBSCBSSN",),
    "tomador_doc": _documento(f"{_DPS}/toma"),
    "tomador_nome": (f"{_DPS}/toma/xNome",),
    "tomador_im": (f"{_DPS}/toma/IM",),
    "tomador_telefone": (f"{_DPS}/toma/fone",),
    "tomador_email": (f"{_DPS}/toma/email",),
    # NT 009 em `infDPS/dest`; no leiaute anterior, em `infDPS/IBSCBS/dest`. Não tem IM.
    "destinatario_doc": _documento(f"{_DPS}/dest", f"{_DPS}/IBSCBS/dest"),
    "destinatario_nome": (f"{_DPS}/dest/xNome", f"{_DPS}/IBSCBS/dest/xNome"),
    "destinatario_telefone": (f"{_DPS}/dest/fone", f"{_DPS}/IBSCBS/dest/fone"),
    "destinatario_email": (f"{_DPS}/dest/email", f"{_DPS}/IBSCBS/dest/email"),
    "indicador_destinatario": (f"{_DPS}/indDest", f"{_DPS}/IBSCBS/indDest"),
    "intermediario_doc": _documento(f"{_DPS}/interm"),
    "intermediario_nome": (f"{_DPS}/interm/xNome",),
    "intermediario_im": (f"{_DPS}/interm/IM",),
    "intermediario_telefone": (f"{_DPS}/interm/fone",),
    "intermediario_email": (f"{_DPS}/interm/email",),
    "servico_codigo": (f"{_SERV}/cServ/cTribNac",),
    "servico_codigo_municipal": (f"{_SERV}/cServ/cTribMun",),
    # NT 008: descrição municipal se houver, senão a nacional.
    "servico_descricao_tributacao": ("infNFSe/xTribMun", "infNFSe/xTribNac"),
    "servico_nbs": (f"{_SERV}/cServ/cNBS",),
    "servico_descricao": (f"{_SERV}/cServ/xDescServ",),
    "local_prestacao": (f"{_SERV}/locPrest/cLocPrestacao",),
    "local_prestacao_nome": ("infNFSe/xLocPrestacao",),
    "local_prestacao_pais": (f"{_SERV}/locPrest/cPaisPrestacao",),
    "issqn_trib": (f"{_TRIB_MUN}/tribISSQN",),
    "issqn_ret": (f"{_TRIB_MUN}/tpRetISSQN",),
    "issqn_municipio_incidencia": ("infNFSe/xLocIncid",),
    "issqn_pais_incidencia": (f"{_TRIB_MUN}/cPaisResult",),
    "issqn_regime_especial": (f"{_DPS}/prest/regTrib/regEspTrib",),
    "issqn_imunidade": (f"{_TRIB_MUN}/tpImunidade",),
    "issqn_suspensao": (f"{_TRIB_MUN}/exigSusp/tpSusp",),
    "issqn_processo_suspensao": (f"{_TRIB_MUN}/exigSusp/nProcesso",),
    "issqn_beneficio": ("infNFSe/valores/tpBM",),
    # O valor apurado pela SEFIN prevalece sobre o informado na DPS.
    "issqn_calculo_bm": ("infNFSe/valores/vCalcBM", f"{_TRIB_MUN}/BM/vRedBCBM"),
    # As duas parcelas do Total de Ajustes (`_total_de_ajustes`).
    "issqn_ajuste": (f"{_DPS}/valores/vAjusteBC/vAjusteBCISSQN",),
    "issqn_ajuste_calculado": ("infNFSe/valores/vCalcAjusteBCISSQN",),
    # Leiaute anterior à NT 009.
    "issqn_deducoes": ("infNFSe/valores/vCalcDR", f"{_DPS}/valores/vDedRed/vDR"),
    # A alíquota aplicada pela SEFIN prevalece sobre a informada na DPS (opcional).
    "issqn_aliq": ("infNFSe/valores/pAliqAplic", f"{_TRIB_MUN}/pAliq"),
    "issqn_base": ("infNFSe/valores/vBC",),
    "issqn_valor": ("infNFSe/valores/vISSQN",),
    "ret_irrf": (f"{_TRIB_FED}/vRetIRRF",),
    "ret_cp": (f"{_TRIB_FED}/vRetCP",),
    "ret_csll": (f"{_TRIB_FED}/vRetCSLL",),
    "pis": (f"{_TRIB_FED}/piscofins/vPis",),
    "cofins": (f"{_TRIB_FED}/piscofins/vCofins",),
    "ret_pis_cofins": (f"{_TRIB_FED}/piscofins/tpRetPisCofins",),
    "valor_servico": (f"{_DPS}/valores/vServPrest/vServ", "infNFSe/valores/vServPrest/vServ"),
    "desconto_incond": (f"{_DPS}/valores/vDescCondIncond/vDescIncond",),
    "desconto_cond": (f"{_DPS}/valores/vDescCondIncond/vDescCond",),
    "valor_liquido": ("infNFSe/valores/vLiq", "infNFSe/valores/vLiqNfse"),
    "total_retencoes": ("infNFSe/valores/vTotalRet",),
    # IBS/CBS: classificação vem da DPS (NT 009 em `trib`; antes, em `trib/gIBSCBS`);
    # base, alíquotas e valores vêm da SEFIN, em `infNFSe/IBSCBS`.
    "ibs_cst": (
        f"{_DPS}/IBSCBS/valores/trib/CST",
        f"{_DPS}/IBSCBS/valores/trib/gIBSCBS/CST",
    ),
    "ibs_class": (
        f"{_DPS}/IBSCBS/valores/trib/cClassTrib",
        f"{_DPS}/IBSCBS/valores/trib/gIBSCBS/cClassTrib",
    ),
    "ibs_indicador_operacao": (f"{_DPS}/IBSCBS/cIndOp",),
    "ibs_localidade": ("infNFSe/IBSCBS/cLocalidadeIncid",),
    "ibs_localidade_nome": ("infNFSe/IBSCBS/xLocalidadeIncid",),
    "ibs_base": ("infNFSe/IBSCBS/valores/vBC",),
    "p_ibs_uf": ("infNFSe/IBSCBS/valores/uf/pIBSUF",),
    "p_red_ibs_uf": ("infNFSe/IBSCBS/valores/uf/pRedAliqUF",),
    "p_efet_ibs_uf": ("infNFSe/IBSCBS/valores/uf/pAliqEfetUF",),
    "p_ibs_mun": ("infNFSe/IBSCBS/valores/mun/pIBSMun",),
    "p_red_ibs_mun": ("infNFSe/IBSCBS/valores/mun/pRedAliqMun",),
    "p_efet_ibs_mun": ("infNFSe/IBSCBS/valores/mun/pAliqEfetMun",),
    "p_cbs": ("infNFSe/IBSCBS/valores/fed/pCBS",),
    "p_red_cbs": ("infNFSe/IBSCBS/valores/fed/pRedAliqCBS",),
    "p_efet_cbs": ("infNFSe/IBSCBS/valores/fed/pAliqEfetCBS",),
    "ibs_total": ("infNFSe/IBSCBS/totCIBS/gIBS/vIBSTot",),
    "ibs_uf": ("infNFSe/IBSCBS/totCIBS/gIBS/gIBSUFTot/vIBSUF",),
    "ibs_mun": ("infNFSe/IBSCBS/totCIBS/gIBS/gIBSMunTot/vIBSMun",),
    "cbs_valor": ("infNFSe/IBSCBS/totCIBS/gCBS/vCBS",),
    "atividade_sn": (f"{_SERV}/cServ/cAtvSN",),
    "ajuste_calculado_ibscbs": ("infNFSe/IBSCBS/valores/vCalcAjusteBCIBSCBS",),
    "ajuste_comext": (f"{_DPS}/valores/vAjusteBC/vAjusteBCIBSCBSComExt",),
    "sn_receita_bruta": ("infNFSe/IBSCBS/valores/vReceitaBrutaSN",),
    "sn_p_ibs": ("infNFSe/IBSCBS/totCIBS/gTribSN/pIBSSN",),
    "sn_v_ibs": ("infNFSe/IBSCBS/totCIBS/gTribSN/vIBSSN",),
    "sn_p_cbs": ("infNFSe/IBSCBS/totCIBS/gTribSN/pCBSSN",),
    "sn_v_cbs": ("infNFSe/IBSCBS/totCIBS/gTribSN/vCBSSN",),
    # Valor total da NFS-e com IBS/CBS (líquido + tributos), informado pela SEFIN.
    "valor_total_nf": ("infNFSe/IBSCBS/totCIBS/vTotNF",),
}

_UNIDADES = f"{_DPS}/IBSCBS/imovel/gUnidImob"

#: Informações complementares na ordem e com os rótulos da NT 008 (bloco "Informações
#: complementares"; notas 9 e 10 na página 23 da v1.03.01). Elemento repetido (`xItemPed` e `gUnidImob`, até 99)
#: sai inteiro, e a inscrição imobiliária da obra e a dos imóveis dividem o mesmo rótulo.
#: `xOutInf` fica em `infNFSe` nos dois leiautes, não em `serv/infoCompl`.
INFORMACOES_COMPLEMENTARES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Inf. Cont.:", (f"{_SERV}/infoCompl/xInfComp",)),
    ("NFS-e Subst.:", (f"{_DPS}/subst/chSubstda",)),
    ("Doc. Ref.:", (f"{_SERV}/infoCompl/docRef",)),
    ("Inf. Obra - Cód. Obra:", (f"{_SERV}/obra/cObra",)),
    ("Inf. Obra - CIB:", (f"{_SERV}/obra/cCIB",)),
    ("Inf. Obra - CEP:", (f"{_SERV}/obra/end/CEP",)),
    ("Inf. Obra - CEP Ext.:", (f"{_SERV}/obra/end/endExt/cEndPost",)),
    ("Inf. Imóvel - CIB:", (f"{_UNIDADES}/cCIB",)),
    ("Inf. Imóvel - CEP:", (f"{_UNIDADES}/end/CEP",)),
    ("Insc. Imob.:", (f"{_SERV}/obra/inscImobFisc", f"{_UNIDADES}/inscImobFisc")),
    ("Cod. Evt.:", (f"{_SERV}/atvEvento/idAtvEvt",)),
    ("Doc. Tec.:", (f"{_SERV}/infoCompl/idDocTec",)),
    ("Núm. Ped.:", (f"{_SERV}/infoCompl/xPed",)),
    ("Item Ped.:", (f"{_SERV}/infoCompl/gItemPed/xItemPed",)),
    ("Inf. A. T. Mun.:", ("infNFSe/xOutInf",)),
)

_TOT_TRIB = f"{_DPS}/valores/trib/totTrib"


#: Nome do campo extraído -> atributo em `DanfseData`.
#: Existe porque o nome no leiaute (`cTribNac`) e o nome no modelo
#: (`codigo_tributacao`) não são os mesmos, e mapear explicitamente é mais
#: seguro que renomear o modelo para acompanhar o XML.
MAPA_MODELO: dict[str, str] = {
    "servico_codigo": "codigo_tributacao",
    "servico_nbs": "codigo_nbs",
    "servico_descricao": "descricao_servico",
}


def _no(raiz, caminho: str):
    """Primeiro elemento que casa com o caminho (nome local por nível), ou `None`."""
    atual = raiz
    for parte in caminho.split("/"):
        proximo = None
        for filho in atual:
            if local(filho.tag) == parte:
                proximo = filho
                break
        if proximo is None:
            return None
        atual = proximo
    return atual


def _procurar(raiz, caminhos: tuple[str, ...]) -> str | None:
    """Primeiro valor não vazio entre os caminhos candidatos."""
    for caminho in caminhos:
        elemento = _no(raiz, caminho)
        if elemento is not None:
            valor = texto(elemento)
            if valor:
                return valor
    return None


def _todos(raiz, caminho: str) -> list[str]:
    """Valores não vazios de todos os elementos que casam com o caminho, na ordem do documento."""
    nos = [raiz]
    for parte in caminho.split("/"):
        nos = [filho for no in nos for filho in no if local(filho.tag) == parte]
    return [valor for no in nos if (valor := texto(no))]


def _caminhos_das_pessoas(tp_emit: str | None) -> dict[str, tuple[str, ...]]:
    """`CAMINHOS` com o grupo `emit` da nota no lugar de quem emitiu a DPS.

    Na importação de serviço (`tpEmit` 2 e 3) `emit` é o tomador ou o intermediário, e a DPS o traz sem nome nem
    endereço (E0225, E0236, E0295 e E0291, Anexo I v1.02); o prestador do exterior está inteiro em `prest`.
    """
    emissor = {"2": "tomador", "3": "intermediario"}.get(tp_emit or "")
    if emissor is None:
        return CAMINHOS
    trocados = dict(CAMINHOS)
    for campo in ("doc", "nome", "im", "telefone", "email"):
        do_prestador = CAMINHOS[f"prestador_{campo}"]
        do_emit = tuple(c for c in do_prestador if c.startswith("infNFSe/emit/"))
        trocados[f"prestador_{campo}"] = tuple(c for c in do_prestador if c not in do_emit)
        trocados[f"{emissor}_{campo}"] = CAMINHOS[f"{emissor}_{campo}"] + do_emit
    return trocados


def _pessoa(raiz, prefixo: str, caminhos: dict[str, tuple[str, ...]]) -> Pessoa | None:
    """Monta uma pessoa a partir dos campos com o prefixo informado."""
    da_pessoa = caminhos[f"{prefixo}_doc"]
    nacional = _procurar(raiz, tuple(c for c in da_pessoa if not c.endswith("/NIF")))
    documento = nacional or _procurar(raiz, da_pessoa) or ""
    nome = _procurar(raiz, caminhos[f"{prefixo}_nome"]) or ""
    if not documento and not nome:
        return None

    # O endereço fica no PAI do campo de documento. Na DPS (`toma`, `prest`, `dest`, `interm`), os
    # campos de logradouro ficam em `end`, IRMÃOS de `endNac` (que só carrega cMun/CEP). O emitente
    # da NFS-e (`emit`) não tem `end`: traz tudo em `enderNac`, inclusive a UF.
    # Alguns leiautes trazem o endereço sem grupo nenhum.
    bases = tuple(
        dict.fromkeys(caminho.rsplit("/", 1)[0] for caminho in caminhos[f"{prefixo}_doc"])
    )

    def candidatos(*sufixos: str) -> tuple[str, ...]:
        return tuple(f"{base}/{sufixo}" for base in bases for sufixo in sufixos)

    endereco_partes: list[str] = []
    for sufixo in ("xLgr", "nro", "xCpl", "xBairro"):
        valor = _procurar(raiz, candidatos(f"end/{sufixo}", f"enderNac/{sufixo}", sufixo))
        if valor:
            endereco_partes.append(valor)

    codigo_municipio = _procurar(raiz, candidatos("enderNac/cMun", "end/endNac/cMun")) or ""
    nome_municipio, uf_tabela = localidades.municipio(codigo_municipio) or ("", "")

    return Pessoa(
        documento=documento,
        documento_e_nif=bool(documento) and not nacional,
        nome=nome,
        inscricao_municipal=_procurar(raiz, caminhos.get(f"{prefixo}_im", ())) or "",
        telefone=_procurar(raiz, caminhos[f"{prefixo}_telefone"]) or "",
        email=_procurar(raiz, caminhos[f"{prefixo}_email"]) or "",
        endereco=", ".join(endereco_partes),
        codigo_municipio=codigo_municipio,
        # No exterior, a cidade e o código postal (`endExt`) ocupam os mesmos campos (NT 008 v1.03, p. 17).
        municipio=nome_municipio or _procurar(raiz, candidatos("end/endExt/xCidade")) or "",
        # A UF do XML (só o emitente tem) prevalece sobre a da tabela.
        uf=_procurar(raiz, candidatos("enderNac/UF")) or uf_tabela,
        cep=_procurar(raiz, candidatos("enderNac/CEP", "end/endNac/CEP", "end/endExt/cEndPost"))
        or "",
    )


def _uf_do_municipio(codigo: str | None) -> str:
    achado = localidades.municipio(codigo or "")
    return achado[1] if achado else ""


def _pais(codigo_pais: str | None, codigo_municipio: str | None) -> str:
    """País ISO do XML; sem ele, um município IBGE informado significa Brasil (NT 008: "Ex.: BR")."""
    if codigo_pais:
        return codigo_pais.upper()
    return "BR" if codigo_municipio else ""


def _imprime_pis_cofins(competencia: str, *, informado: bool) -> bool:
    """NT 008 v1.03.01 (2.4.5, nota 7, página 23): a linha sai "para as NFS-e emitidas com data de competência até o final do
    ano-calendário de 2026".

    De 01/01 a 28/02/2027 o comunicado conjunto RFB/CGIBS de 23/12/2026 (item 2) mantém PIS/Cofins devidos, e a nota ainda
    não foi ajustada: a linha sai se o XML informa algum dos três campos, para não esconder valor devido
    (`docs/DECISOES.md`). Competência ilegível não suprime nada.
    """
    try:
        data = date.fromisoformat(competencia)
    except ValueError:
        return True
    return data < incidencia.INICIO_PREVISTO_NA_LEI or (
        informado and not incidencia.ha_incidencia(data)
    )


def _soma(parcelas: dict[str, str]) -> str | Decimal:
    """A soma das parcelas que o XML informa; nenhuma informada é vazio, que o impresso mostra como traço."""
    informadas = [exigir_decimal(lido, campo) for campo, lido in parcelas.items() if lido]
    return sum(informadas, Decimal(0)) if informadas else ""


def _total_de_ajustes(valor: Callable[[str], str]) -> str | Decimal:
    """NT 008 v1.03.01 (2.4.5, página 20): `vAjusteBCISSQN` + `vCalcAjusteBCISSQN`, sem o ajuste do IBS/CBS.

    A SEFIN calcula o segundo do percentual ou dos documentos (Anexo I v1.02), nunca do valor informado no primeiro.
    """
    ajustes = _soma(
        {
            "vAjusteBCISSQN": valor("issqn_ajuste"),
            "vCalcAjusteBCISSQN": valor("issqn_ajuste_calculado"),
        }
    )
    return valor("issqn_deducoes") if ajustes == "" else ajustes


def _ajustes_da_base(valor: Callable[[str], str]) -> str:
    """NT 008 v1.03.01 (2.4.5, p. 21): a soma do que reduz a base do IBS/CBS, impressa sem sinal."""
    soma = _soma(
        {
            "vDescIncond": valor("desconto_incond"),
            "vCalcAjusteBCIBSCBS": valor("ajuste_calculado_ibscbs"),
            "vISSQN": valor("issqn_valor"),
            "vPis": valor("pis"),
            "vCofins": valor("cofins"),
            "vAjusteBCIBSCBSComExt": valor("ajuste_comext"),
        }
    )
    return moeda(abs(soma)) if isinstance(soma, Decimal) else ""


def _tributacao_federal(valor: Callable[[str], str]) -> TributacaoFederal:
    """NT 008 v1.03.01 (2.4.5, página 20): "Quando tpRetPisCofins = 1 (PIS/COFINS Retido)", as contribuições sociais
    retidas são "o somatório dos valores informados nos campos vRetCSLL, vPis e vCofins" e o débito de apuração própria
    é "0,00 (zero)". "Nos demais casos", cada campo sai com o próprio valor."""
    csll, pis, cofins = valor("ret_csll"), valor("pis"), valor("cofins")
    contribuicoes: str | Decimal = csll
    if valor("ret_pis_cofins") == PIS_COFINS_RETIDOS:
        contribuicoes = _soma({"vRetCSLL": csll, "vPis": pis, "vCofins": cofins})
        pis = cofins = "0"
    return TributacaoFederal(
        ret_irrf=moeda(valor("ret_irrf")),
        ret_cp=moeda(valor("ret_cp")),
        contribuicoes_retidas=moeda(contribuicoes),
        pis_debito=moeda(pis),
        cofins_debito=moeda(cofins),
        ret_pis_cofins=valor("ret_pis_cofins"),
        imprime_pis_cofins=_imprime_pis_cofins(
            valor("competencia"),
            informado=any(valor(campo) for campo in ("pis", "cofins", "ret_pis_cofins")),
        ),
    )


def _tributos_aproximados(raiz) -> TributosAproximados:
    """Lei 12.741/2012: valor (`vTotTrib`), percentual (`pTotTrib`) ou alíquota do Simples (`pTotTribSN`), o que a DPS
    trouxer: o leiaute só aceita um deles."""
    for grupo, sufixo in (("vTotTrib", ""), ("pTotTrib", "%")):
        valores = [
            _procurar(raiz, (f"{_TOT_TRIB}/{grupo}/{grupo}{esfera}",))
            for esfera in ("Fed", "Est", "Mun")
        ]
        if any(valores):
            prefixo = "R$ " if grupo == "vTotTrib" else ""
            federal, estadual, municipal = (
                f"{prefixo}{moeda(valor)}{sufixo}" if valor else "" for valor in valores
            )
            return TributosAproximados(federal=federal, estadual=estadual, municipal=municipal)
    simples = _procurar(raiz, (f"{_TOT_TRIB}/pTotTribSN",))
    return TributosAproximados(simples_nacional=percentual(simples) if simples else "")


_RE_CHAVE = re.compile(r"^NFS(.+)$")


def extrair_chave(raiz) -> str:
    """Chave da NFS-e, do atributo `Id` de `infNFSe` (prefixo `NFS` removido)."""
    for elemento in raiz.iter():
        if local(elemento.tag) == "infNFSe":
            identificador = elemento.get("Id") or ""
            achado = _RE_CHAVE.match(identificador)
            return achado.group(1) if achado else identificador
    return ""


def parse_danfse(xml: bytes | str) -> DanfseData:
    """Extrai o modelo do DANFSe a partir do XML autorizado.

    Levanta :class:`~notasbr.erros.XmlInvalido` se o conteúdo não for XML legível.
    """
    dados_bytes = xml.encode("utf-8") if isinstance(xml, str) else xml
    raiz = parse_seguro(dados_bytes)

    def valor(campo: str) -> str:
        return _procurar(raiz, CAMINHOS[campo]) or ""

    dados = DanfseData()
    dados.chave_acesso = extrair_chave(raiz)
    if dados.chave_acesso:
        dados.qr_code_url = f"{URL_CONSULTA_PUBLICA}{dados.chave_acesso}"

    for campo in (
        "numero",
        "competencia",
        "data_processamento",
        "numero_dps",
        "serie_dps",
        "data_emissao_dps",
        "situacao",
        "finalidade",
        "ambiente",
        "municipio",
        "servico_codigo",
        "servico_nbs",
        "servico_descricao",
        "local_prestacao",
    ):
        achado = _procurar(raiz, CAMINHOS[campo])
        atributo = MAPA_MODELO.get(campo, campo)
        if achado:
            setattr(dados, atributo, achado)
        else:
            dados.ausentes.append(campo)

    dados.local_emissao = valor("local_emissao")
    dados.tipo_ambiente = valor("tipo_ambiente")
    dados.emitente = valor("emitente")

    pessoas = _caminhos_das_pessoas(_procurar(raiz, CAMINHOS["emitente"]))
    dados.prestador = _pessoa(raiz, "prestador", pessoas) or Pessoa()
    dados.uf_emissao = _procurar(raiz, ("infNFSe/emit/enderNac/UF",)) or dados.prestador.uf
    dados.prestador.opcao_simples = valor("prestador_opcao_simples")
    dados.prestador.regime_simples = valor("prestador_regime_simples")
    dados.prestador.regime_simples_ibscbs = valor("prestador_regime_simples_ibscbs")
    dados.tomador = _pessoa(raiz, "tomador", pessoas)
    dados.intermediario = _pessoa(raiz, "intermediario", pessoas)
    dados.destinatario = _pessoa(raiz, "destinatario", pessoas)
    # NT 008, nota 3: destinatário que é o próprio tomador sai só como mensagem. Vale para o
    # `indDest = 0` (o leiaute nem traz `dest`) e para um `dest` com o documento do tomador.
    # Documento vazio (`cNaoNIF`) não identifica ninguém: dois vazios não são a mesma pessoa.
    if dados.destinatario is None:
        dados.destinatario_e_tomador = valor("indicador_destinatario") == "0"
    elif (
        dados.tomador is not None
        and dados.destinatario.documento
        and dados.destinatario.documento == dados.tomador.documento
    ):
        dados.destinatario = None
        dados.destinatario_e_tomador = True

    dados.codigo_tributacao_municipal = valor("servico_codigo_municipal")
    dados.codigo_atividade_sn = valor("atividade_sn")
    dados.descricao_tributacao = valor("servico_descricao_tributacao")
    dados.local_prestacao_nome = valor("local_prestacao_nome")
    dados.local_prestacao_uf = _uf_do_municipio(dados.local_prestacao)
    dados.local_prestacao_pais = _pais(valor("local_prestacao_pais"), dados.local_prestacao)

    trib_issqn = valor("issqn_trib")
    dados.issqn = TributacaoIssqn(
        trib_issqn=trib_issqn,
        municipio_incidencia=valor("issqn_municipio_incidencia"),
        uf_incidencia=_uf_do_municipio(dados.municipio),
        pais_incidencia=_pais(valor("issqn_pais_incidencia"), dados.municipio),
        regime_especial=valor("issqn_regime_especial"),
        tipo_imunidade=valor("issqn_imunidade"),
        tipo_suspensao=valor("issqn_suspensao"),
        processo_suspensao=valor("issqn_processo_suspensao"),
        beneficio_municipal=valor("issqn_beneficio"),
        calculo_bm=moeda(valor("issqn_calculo_bm")),
        total_deducoes=moeda(_total_de_ajustes(valor)),
        retencao=valor("issqn_ret"),
        aliquota=valor("issqn_aliq"),
        base_calculo=moeda(valor("issqn_base")),
        valor=moeda(valor("issqn_valor")),
        nao_sujeito=trib_issqn == "4",
    )
    dados.federal = _tributacao_federal(valor)

    dados.totais = Totais(
        valor_servico=moeda(valor("valor_servico")),
        desconto_incondicionado=moeda(valor("desconto_incond")),
        desconto_condicionado=moeda(valor("desconto_cond")),
        total_retencoes=moeda(valor("total_retencoes")),
        valor_liquido=moeda(valor("valor_liquido")),
        valor_liquido_mais_ibs_cbs=moeda(valor("valor_total_nf")),
    )

    localidade = valor("ibs_localidade")
    dados.ibscbs = TributacaoIbsCbs(
        cst_class=" / ".join(filter(None, [valor("ibs_cst"), valor("ibs_class")])),
        indicador_operacao=valor("ibs_indicador_operacao"),
        codigo_localidade_incidencia=localidade,
        nome_localidade_incidencia=valor("ibs_localidade_nome"),
        uf_localidade_incidencia=_uf_do_municipio(localidade),
        base_calculo=moeda(valor("ibs_base")),
        reducao_aliquota_uf=valor("p_red_ibs_uf"),
        reducao_aliquota_mun=valor("p_red_ibs_mun"),
        reducao_aliquota_cbs=valor("p_red_cbs"),
        aliquota_ibs_uf=valor("p_ibs_uf"),
        aliquota_ibs_mun=valor("p_ibs_mun"),
        aliquota_efetiva_uf=valor("p_efet_ibs_uf"),
        aliquota_efetiva_mun=valor("p_efet_ibs_mun"),
        valor_ibs_uf=moeda(valor("ibs_uf")),
        valor_ibs_mun=moeda(valor("ibs_mun")),
        total_ibs=moeda(valor("ibs_total")),
        aliquota_cbs=valor("p_cbs"),
        aliquota_efetiva_cbs=valor("p_efet_cbs"),
        valor_cbs=moeda(valor("cbs_valor")),
        total_ibs_cbs=moeda(_soma({"vIBSTot": valor("ibs_total"), "vCBS": valor("cbs_valor")})),
    )
    if dados.tem_ibscbs():
        dados.ibscbs.ajustes_base = _ajustes_da_base(valor)
    dados.simples = SimplesNacional(
        receita_bruta=moeda(valor("sn_receita_bruta")),
        aliquota_ibs=valor("sn_p_ibs"),
        valor_ibs=moeda(valor("sn_v_ibs")),
        aliquota_cbs=valor("sn_p_cbs"),
        valor_cbs=moeda(valor("sn_v_cbs")),
    )

    dados.informacoes_complementares = [
        f"{rotulo} {', '.join(valores)}"
        for rotulo, caminhos in INFORMACOES_COMPLEMENTARES
        if (valores := [valor for caminho in caminhos for valor in _todos(raiz, caminho)])
    ]
    dados.tributos_aproximados = _tributos_aproximados(raiz)

    dados.versao_layout = raiz.get("versao") or ""

    return dados
