"""Regras do Anexo I v1.02 que se decidem com o conteúdo fiscal da DPS (regime, pessoas, ISSQN, retenções, IBS/CBS).

Cada regra é `(violada, código, tag a corrigir, o que a regra pede)` e cita a linha da aba "RN DPS_NFS-e 1.02" de
`sources/oficiais/nfse-nacional-v102-2026-12-14/`. As de quem emite a DPS (`de_quem_emite`) vêm antes das
outras. Ficam com a SEFIN as que dependem de cadastro (CNPJ, CPF, CNC, Simples), do convênio ou da parametrização do
município e da calculadora do IBS/CBS: a recusa volta com o código dela.
"""

from __future__ import annotations

from decimal import Decimal

from app.danfse.localidades import municipio
from app.nfse.dps import (
    AGUAS_MARITIMAS,
    INCIDENCIA_NO_LOCAL_DA_PRESTACAO,
    INCIDENCIA_NO_TOMADOR,
    PAIS_BRASIL_ISO3166_1,
    PAIS_DESCONHECIDO,
    SUBITENS_COM_OBRA,
    SUBITENS_DE_CONSTRUCAO,
    AjusteBC,
    DpsInput,
    Endereco,
    EnderecoExterior,
    Tomador,
    TributosFederais,
    email_valido,
)
from notasbr.cadastros import mesma_raiz, normalizar_cnpj

Regra = tuple[bool, str, str, str]
ZERO = Decimal(0)

#: `tpAjusteBC` que só ajustam a base do IBS/CBS: as regras do ajuste do ISSQN (E0435 e E0445) os excetuam.
AJUSTES_SO_DO_IBSCBS = frozenset({"101", "102", "103", "104", "105", "199"})
#: `tpRetPisCofins` em que o domínio (`TSTipoRetPISCofins`) diz que a CSLL foi retida.
#: `tpRetPisCofins` sem contribuição retida: com os outros, `vRetCSLL` é obrigatório (E0724, linha 591).
NADA_RETIDO = frozenset({"0", "2"})
#: Subitem 22.01, exploração de rodovia.
EXPLORACAO_DE_RODOVIA = "2201"
#: `cIndOp` das operações em águas marítimas (linha 614) e das operações com imóvel (linha 622).
CINDOP_AGUAS_MARITIMAS = frozenset(
    {"100101", "100102", "100201", "100301", "100302", "100401", "100501", "100502", "100601"}
)
CINDOP_IMOVEL = frozenset({"020101", "020201", "020202", "020301", "020401"})
#: `cIndOp` que exigem a unidade imobiliária (linha 633).
CINDOP_UNIDADE = frozenset({"020101", "020201", "020301"})
#: `tpAjusteBC` do ISSQN que não se somam a ajuste por percentual ou valor (linha 476).
AJUSTES_POR_DOCUMENTO = frozenset({"2", "5", "6", "7", "8", "9", "99"})
#: `tpAjusteBC` que exigem a descrição `xTpAjusteBC` (linha 479).
AJUSTES_COM_DESCRICAO = frozenset({"99", "199"})
#: Subitens em que `tpOper` vale sem compra governamental (linha 616).
SUBITENS_TP_OPER = ("1712", "1005")
ALIQUOTA_MAXIMA = Decimal(5)
ALIQUOTA_MINIMA_DO_SIMPLES_RETIDO = Decimal("1.8")


def _documento(pessoa: Tomador | None) -> str:
    return normalizar_cnpj(pessoa.documento or "") if pessoa is not None else ""


def _no_exterior(pessoa: Tomador | None) -> bool:
    return pessoa is not None and isinstance(pessoa.endereco, EnderecoExterior)


def _no_brasil(pessoa: Tomador | None) -> bool:
    return pessoa is not None and isinstance(pessoa.endereco, Endereco)


def _com_nif(pessoa: Tomador | None) -> bool:
    """Identificada por `NIF` ou por `cNaoNIF`."""
    return pessoa is not None and (pessoa.nif is not None or pessoa.c_nao_nif is not None)


def _email_invalido(pessoa: Tomador | None) -> bool:
    return pessoa is not None and bool(pessoa.email) and not email_valido(str(pessoa.email))


def de_quem_emite(entrada: DpsInput) -> list[Regra]:
    """Quem emite a DPS: o prestador (`tpEmit` 1) ou, na importação de serviço, o tomador (2) ou o intermediário (3)."""
    p = entrada.prestador
    if entrada.tp_emit not in ("2", "3"):
        return [
            (
                any(v is not None for v in (p.nif, p.c_nao_nif, p.nome, p.endereco)),
                "E0112",  # linha 215 (E0114, E0121 e E0128: linhas 218, 225 e 229)
                "prest",
                "o prestador que emite vai só com CNPJ ou CPF: sem NIF, nome nem endereço",
            ),
            (
                entrada.c_motivo_emis_ti is not None,
                "E0029",  # linha 172
                "cMotivoEmisTI",
                "cMotivoEmisTI só é informado quando o tomador ou o intermediário emite (tpEmit 2 ou 3)",
            ),
        ]
    tomador = entrada.tp_emit == "2"
    emitente = entrada.tomador if tomador else entrada.intermediario
    end = p.endereco
    trib = entrada.tributacao
    nbs = entrada.ibscbs.c_nbs if entrada.ibscbs is not None else entrada.c_nbs
    return [
        (
            entrada.c_motivo_emis_ti != "1",
            "E0031",  # linha 173
            "cMotivoEmisTI",
            "a DPS do tomador ou do intermediário exige cMotivoEmisTI = 1, importação de serviço",
        ),
        (
            bool(p.documento),
            "E0086",  # linha 210 (E0109, linha 214, para o CPF)
            "prest",
            "na DPS do tomador ou do intermediário o prestador não tem CNPJ nem CPF",
        ),
        (
            end is None,
            "E0129",  # linha 228
            "prest",
            "a DPS do tomador ou do intermediário exige o prestador do exterior (prest), com o endereço",
        ),
        (
            p.c_nao_nif == "0",
            "E0115",  # linha 219
            "prest.cNaoNIF",
            "cNaoNIF 0 do prestador não é aceito",
        ),
        (
            isinstance(end, Endereco),
            "E0142",  # linha 235 (E0124, linha 230)
            "prest.end",
            "o endereço do prestador é no exterior (endExt)",
        ),
        (
            isinstance(end, EnderecoExterior)
            and end.codigo_pais in (PAIS_BRASIL_ISO3166_1, PAIS_DESCONHECIDO),
            "E0146",  # linha 236
            "prest.end.cPais",
            "o país do prestador tem de existir na tabela ISO e ser diferente do Brasil",
        ),
        (
            not (p.nome or "").strip(),
            "E0122",  # linha 226 (E0123, linha 227)
            "prest.xNome",
            "o prestador do exterior exige nome ou razão social",
        ),
        (
            bool(p.email) and not email_valido(str(p.email)),
            "E0148",  # linha 245
            "prest.email",
            "e-mail do prestador fora da estrutura exigida",
        ),
        (
            emitente is not None
            and bool(
                emitente.nif or emitente.c_nao_nif or emitente.nome.strip() or emitente.endereco
            ),
            # Linhas 269, 272, 279 e 281 (tomador); 339, 342, 349 e 351 (intermediário).
            "E0225" if tomador else "E0295",
            "toma" if tomador else "interm",
            "quem emite a DPS vai só com CNPJ ou CPF: sem NIF, nome nem endereço",
        ),
        (
            nbs is None,
            "E0320",  # linha 381
            "cNBS",
            "a importação de serviço exige um item da NBS",
        ),
        (
            entrada.comercio_exterior is None,
            "E0331",  # linha 386
            "comExt",
            "a importação de serviço exige o grupo de comércio exterior",
        ),
        (
            entrada.info_compl is None or not entrada.info_compl.doc_ref,
            "E0420",  # linha 441
            "docRef",
            "a DPS do tomador ou do intermediário exige o documento de referência (infoCompl/docRef)",
        ),
        (
            trib.trib_issqn != "1",
            "E0531",  # linha 529
            "tribISSQN",
            "na DPS do tomador ou do intermediário a operação é tributável (tribISSQN = 1)",
        ),
        (
            trib.tp_ret_issqn != entrada.tp_emit,
            "E0650" if tomador else "E0652",  # linhas 560 e 561
            "tpRetISSQN",
            f"quem emite a DPS retém o ISSQN (tpRetISSQN = {entrada.tp_emit})",
        ),
    ]


def regras(entrada: DpsInput) -> list[Regra]:
    """Todas as regras do conteúdo. O ISSQN vem antes das pessoas: é o que diz se a operação é de exportação."""
    return [
        *_regime(entrada),
        *_issqn(entrada),
        *_tomador(entrada),
        *_destinatario(entrada),
        *_intermediario(entrada),
        *_servico(entrada),
        *_valores(entrada),
        *_federais(entrada),
        *_ibscbs(entrada),
    ]


def _regime(entrada: DpsInput) -> list[Regra]:
    p = entrada.prestador
    especial = p.reg_esp_trib != "0"
    return [
        (
            p.op_simp_nac != "3" and bool(p.reg_ap_trib_sn),
            "E0162",  # linha 250
            "regApTribSN",
            "regApTribSN só é informado por ME/EPP do Simples (opSimpNac = 3)",
        ),
        (
            especial and entrada.tributacao.trib_issqn != "1",
            "E0172",  # linha 252
            "regEspTrib",
            "imunidade, exportação e não incidência exigem regEspTrib = 0",
        ),
        (
            especial and p.op_simp_nac == "2",
            "E0174",  # linha 253
            "regEspTrib",
            "o MEI (opSimpNac = 2) exige regEspTrib = 0",
        ),
        (
            especial and p.op_simp_nac == "3" and p.reg_ap_trib_sn == "1",
            "E0175",  # linha 254
            "regEspTrib",
            "ME/EPP que apura pelo Simples (regApTribSN = 1) exige regEspTrib = 0",
        ),
        (
            bool(entrada.c_trib_mun) and entrada.op_simp_nac_do_emitente == "2",
            "E0313",  # linha 376
            "cTribMun",
            "o MEI não informa código de tributação municipal",
        ),
        (
            entrada.c_trib_mun == "000",
            "E0315",  # linha 378
            "cTribMun",
            "cTribMun 000 não é permitido",
        ),
    ]


def _tomador(entrada: DpsInput) -> list[Regra]:
    toma = entrada.tomador
    return [
        (
            entrada.tributacao.tp_ret_issqn == "2" and not _documento(toma),
            "E0204",  # linha 264
            "toma",
            "retenção pelo tomador (tpRetISSQN = 2) exige o tomador identificado por CNPJ ou CPF",
        ),
        (
            toma is not None and toma.c_nao_nif == "0",
            "E0226",  # linha 273
            "toma.cNaoNIF",
            "cNaoNIF 0 do tomador não é aceito na Sefin Nacional",
        ),
        (
            # Linha 284, item 1 (o item 2 é a retenção). Só na operação tributável: com exportação, a aba
            # "EXPORTACAO_EMISSÃO_NFS-e" aceita o tomador no exterior neste serviço (cenários 58, 62 e 72).
            entrada.tp_emit == "1"
            and entrada.tributacao.trib_issqn == "1"
            and entrada.c_trib_nac in INCIDENCIA_NO_TOMADOR
            and not (_documento(toma) and _no_brasil(toma)),
            "E0241",
            "toma",
            "serviço com o ISSQN devido no município do tomador exige o CNPJ ou CPF e o endereço nacional dele",
        ),
        (
            _no_exterior(toma) and not _com_nif(toma),
            "E0223",  # linha 270
            "toma.NIF",
            "tomador com endereço no exterior (endExt) é identificado por NIF ou cNaoNIF",
        ),
        (
            _com_nif(toma) and not _no_exterior(toma),
            "E0242",  # linha 291
            "toma.end",
            "tomador identificado por NIF ou cNaoNIF exige o endereço no exterior (endExt)",
        ),
    ]


def _destinatario(entrada: DpsInput) -> list[Regra]:
    if entrada.ibscbs is None:
        return []
    dest, ind_dest = entrada.ibscbs.destinatario, entrada.ibscbs.ind_dest
    return [
        (
            ind_dest == "0" and dest is not None,
            "E0908",  # linha 303
            "dest",
            "com indDest = 0 o destinatário é o tomador e o grupo dest não é informado",
        ),
        (
            ind_dest == "1" and dest is None,
            "E0910",  # linha 304
            "dest",
            "indDest = 1 exige identificar o destinatário no grupo dest",
        ),
        (
            _com_nif(dest) and not _no_exterior(dest),
            "E0923",  # linha 318
            "dest.end",
            "destinatário identificado por NIF ou cNaoNIF exige o endereço no exterior (endExt)",
        ),
        (
            _email_invalido(dest),
            "E0930",  # linha 328
            "dest.email",
            "e-mail do destinatário fora da estrutura exigida",
        ),
    ]


def _intermediario(entrada: DpsInput) -> list[Regra]:
    interm = entrada.intermediario
    retido = entrada.tributacao.tp_ret_issqn == "3"
    documento = _documento(interm)
    return [
        (
            len(documento) == 14 and mesma_raiz(documento, entrada.prestador.documento),
            "E0262",  # linha 333
            "interm.CNPJ",
            "o intermediário não pode ter o CNPJ-base do prestador",
        ),
        (
            retido and not documento,
            "E0264",  # linha 334
            "interm",
            "retenção pelo intermediário (tpRetISSQN = 3) exige o intermediário identificado por CNPJ ou CPF",
        ),
        (
            interm is not None and interm.c_nao_nif == "0",
            "E0286",  # linha 343
            "interm.cNaoNIF",
            "cNaoNIF 0 do intermediário não é aceito na Sefin Nacional",
        ),
        (
            retido and entrada.tp_emit != "3" and not _no_brasil(interm),
            "E0293",  # linha 353
            "interm.end",
            "retenção pelo intermediário (tpRetISSQN = 3) exige o endereço nacional dele",
        ),
        (
            interm is not None and interm.nif is not None and not _no_exterior(interm),
            "E0298",  # linha 356
            "interm.end",
            "intermediário identificado por NIF exige o endereço no exterior (endExt)",
        ),
        (
            _email_invalido(interm),
            "E0300",  # linha 366
            "interm.email",
            "e-mail do intermediário fora da estrutura exigida",
        ),
    ]


def _servico(entrada: DpsInput) -> list[Regra]:
    """Local (linha 369), comércio exterior (387 a 398), obra (402 a 410) e atividade/evento (419 a 431)."""
    local = entrada.c_loc_prestacao or ""
    achadas: list[Regra] = [
        (
            # No 22.01 o local pode ser um trecho de rodovia do cadastro do Sistema Nacional (linha 220 do leiaute),
            # que não é publicado: quem confere é a SEFIN.
            local not in ("", AGUAS_MARITIMAS)
            and not entrada.c_trib_nac.startswith(EXPLORACAO_DE_RODOVIA)
            and municipio(local) is None,
            "E0302",  # linha 369
            "cLocPrestacao",
            "o município da prestação não está na tabela do IBGE",
        )
    ]
    comex = entrada.comercio_exterior
    if comex is not None:
        bens = comex.mov_temp_bens
        achadas += [
            (
                comex.md_prestacao == "0",
                "E0333",  # linha 387
                "mdPrestacao",
                "mdPrestacao 0 não é aceito",
            ),
            (
                comex.mec_af_comex_prestador == "00",
                "E0341",  # linha 392
                "mecAFComexP",
                "mecAFComexP 00 não é aceito",
            ),
            (
                comex.mec_af_comex_tomador == "00",
                "E0343",  # linha 393
                "mecAFComexT",
                "mecAFComexT 00 não é aceito",
            ),
            (
                bens == "0",
                "E0345",  # linha 394
                "movTempBens",
                "movTempBens 0 não é aceito",
            ),
            (
                bens == "2" and not comex.n_duimp,
                "E0352",  # linha 395
                "nDUIMP",
                "movTempBens = 2 exige nDUIMP",
            ),
            (
                bens == "1" and bool(comex.n_duimp or comex.n_due),
                "E0354",  # linha 396
                "movTempBens",
                "movTempBens = 1 não admite nDUIMP nem nDUE",
            ),
            (
                bens == "3" and not comex.n_due,
                "E0356",  # linha 398
                "nDUE",
                "movTempBens = 3 exige nDUE",
            ),
        ]
    obra = entrada.obra
    if obra is not None:
        end = obra.endereco
        no_exterior = end is not None and end.exterior is not None
        achadas += [
            (
                entrada.c_trib_nac not in SUBITENS_COM_OBRA and entrada.c_trib_nac != "990101",
                "E0372",  # linha 402
                "obra",
                "o grupo de obra só vale nos subitens de obra da E0370 e no código 99.01.01",
            ),
            (
                bool(entrada.c_pais_prestacao) and end is not None and end.cep is not None,
                "E0382",  # linha 408
                "CEP",
                "obra no exterior (cPaisPrestacao informado) não tem CEP: informe endExt",
            ),
            (
                bool(entrada.c_pais_prestacao) and not no_exterior,
                "E0384",  # linha 409
                "endExt",
                "obra no exterior (cPaisPrestacao informado) é identificada pelo endereço no exterior (endExt), e não "
                "pelo cObra ou pelo cCIB",
            ),
            (
                not entrada.c_pais_prestacao and no_exterior,
                "E0386",  # linha 410
                "endExt",
                "obra em município brasileiro (cLocPrestacao) não leva endereço no exterior",
            ),
        ]
    evento = entrada.atv_evento
    if evento is not None:
        fora = evento.endereco is not None and evento.endereco.exterior is not None
        achadas += [
            (
                not entrada.c_trib_nac.startswith(("12", "1710"))
                and entrada.c_trib_nac != "990101",
                "E0392",  # linha 419
                "atvEvento",
                "atvEvento só vale no item 12, no subitem 17.10 e no código 99.01.01",
            ),
            (
                evento.c_mun is not None
                and not entrada.c_pais_prestacao
                and evento.c_mun == (entrada.c_loc_prestacao or entrada.c_mun_emissor),
                "E0394",  # linha 424
                "atvEvento.cMun",
                "o município do evento só é informado quando difere do local da prestação",
            ),
            (
                bool(entrada.c_pais_prestacao) and evento.endereco is not None and not fora,
                "E0402",  # linha 430 (e E0400, linha 429: o CEP no lugar do endereço no exterior)
                "atvEvento.end",
                "evento com a prestação no exterior exige o endereço no exterior, sem CEP",
            ),
            (
                not entrada.c_pais_prestacao and fora,
                "E0404",  # linha 431
                "atvEvento.end",
                "evento com a prestação no Brasil não admite endereço no exterior",
            ),
        ]
    return achadas


def _valores(entrada: DpsInput) -> list[Regra]:
    """Descontos, retenções e ajustes contra o valor do serviço (linhas 450 a 464, 521 e 522)."""
    valor = Decimal(entrada.valor)
    incond = entrada.v_desc_incond or ZERO
    cond = entrada.v_desc_cond or ZERO
    fed = entrada.tributacao.federais or TributosFederais()
    retencoes = (fed.v_ret_cp or ZERO) + (fed.v_ret_irrf or ZERO) + (fed.v_ret_csll or ZERO)
    ajuste = entrada.ajuste_bc or AjusteBC()
    do_issqn = (
        ajuste.p_ajuste_issqn is not None
        or ajuste.v_ajuste_issqn is not None
        or any(doc.tp_ajuste not in AJUSTES_SO_DO_IBSCBS for doc in ajuste.documentos)
    )
    bm = entrada.tributacao.bm
    reducao = (bm.v_red_bc if bm is not None else None) or ZERO
    comex = ajuste.v_ajuste_ibscbs_comext
    percentual = ajuste.p_ajuste_issqn
    return [
        (
            # Acima de 100 a montagem já recusa (`_validar_ajuste_bc`): aqui fica a outra ponta da regra.
            percentual is not None and percentual <= 0,
            "E0453",  # linha 471
            "pAjusteBCISSQN",
            "o percentual de ajuste da base do ISSQN tem de ser maior que 0 e no máximo 100",
        ),
        (
            (percentual is not None or ajuste.v_ajuste_issqn is not None)
            and any(doc.tp_ajuste in AJUSTES_POR_DOCUMENTO for doc in ajuste.documentos),
            "E0462",  # linha 476
            "docAjusteBC",
            "com ajuste da base do ISSQN por percentual ou valor, não há ajuste por documento dos tipos 2, 5 a 9 e 99",
        ),
        (
            any(
                doc.tp_ajuste in AJUSTES_COM_DESCRICAO and not (doc.x_tp_ajuste or "").strip()
                for doc in ajuste.documentos
            ),
            "E0465",  # linha 479
            "xTpAjusteBC",
            "tpAjusteBC 99 e 199 exigem a descrição xTpAjusteBC",
        ),
        (
            any(doc.v_ajuste_aplic > valor for doc in ajuste.documentos),
            "E0467",  # linha 481
            "vAjusteAplic",
            "o valor do ajuste aplicado não pode passar de vServ",
        ),
        (
            valor < incond + (ajuste.v_ajuste_issqn or ZERO) + reducao,
            "E0427",  # linha 450
            "vServ",
            "vServ tem de cobrir o desconto incondicionado, o ajuste da base do ISSQN e o benefício municipal",
        ),
        (
            # O ISSQN retido também entra na soma da regra, mas quem o calcula é a SEFIN: aqui, só o declarado.
            valor < incond + cond + retencoes,
            "E0428",  # linha 451
            "vServ",
            "vServ tem de cobrir os descontos e as retenções de CP, IRRF e CSLL",
        ),
        (
            entrada.v_desc_incond is not None and not 0 < incond < valor,
            "E0431",  # linha 456
            "vDescIncond",
            "o desconto incondicionado tem de ser maior que zero e menor que vServ",
        ),
        (
            entrada.v_desc_cond is not None and not 0 < cond < valor,
            "E0432",  # linha 459
            "vDescCond",
            "o desconto condicionado tem de ser maior que zero e menor que vServ",
        ),
        (
            do_issqn and entrada.tributacao.trib_issqn != "1",
            "E0435",  # linha 462
            "vAjusteBC",
            "imunidade, exportação e não incidência não admitem ajuste da base do ISSQN",
        ),
        (
            entrada.ajuste_bc is not None and entrada.prestador.op_simp_nac == "2",
            "E0436",  # linha 463
            "vAjusteBC",
            "o MEI não informa ajuste de base de cálculo",
        ),
        (
            do_issqn and entrada.prestador.reg_esp_trib != "0",
            "E0445",  # linha 464
            "vAjusteBC",
            "prestador com regime especial não informa ajuste da base do ISSQN",
        ),
        (
            comex is not None
            and entrada.tributacao.trib_issqn != ("3" if entrada.tp_emit == "1" else "1"),
            "E0500",  # linha 521
            "vAjusteBCIBSCBSComExt",
            "o ajuste do comércio exterior só vale na exportação (tribISSQN = 3) ou na importação de serviço (tpEmit 2 ou 3)",
        ),
        (
            comex is not None and -comex > valor,
            "E0501",  # linha 522
            "vAjusteBCIBSCBSComExt",
            "o ajuste negativo do comércio exterior não pode passar de vServ em valor absoluto",
        ),
    ]


def _issqn(entrada: DpsInput) -> list[Regra]:
    """Imunidade, suspensão, benefício, retenção e alíquota (linhas 526 a 575).

    E0621/E0628 e E0625/E0631 são pares com o convênio ativo e inativo e dizem o mesmo nos dois casos. Com benefício
    municipal não se decidem aqui: só o município conhece o tipo dele. E0617, E0619, E0635 e E0640 dependem do convênio.
    """
    trib = entrada.tributacao
    regime = entrada.prestador.op_simp_nac
    especial = entrada.prestador.reg_esp_trib != "0"
    retido = trib.tp_ret_issqn != "1"
    tributavel = trib.trib_issqn == "1"
    aliquota, bm = trib.p_aliq, trib.bm
    pelo_simples = regime == "3" and entrada.prestador.reg_ap_trib_sn == "1" and bm is None
    codigo = entrada.c_trib_nac
    return [
        (
            tributavel
            and entrada.tp_emit == "1"
            and bool(entrada.c_pais_prestacao)
            and (
                codigo in INCIDENCIA_NO_LOCAL_DA_PRESTACAO
                or (codigo in INCIDENCIA_NO_TOMADOR and _no_exterior(entrada.tomador))
            ),
            "E0530",  # linha 526: cenários 26, 54, 92, 96, 106 e 110
            "tribISSQN",
            "com a prestação no exterior e a incidência deste serviço fora do Brasil, a operação é exportação "
            "(tribISSQN = 3) e não tributável",
        ),
        (
            (trib.trib_issqn == "2") != (trib.tp_imunidade is not None),
            "E0592",  # linha 534
            "tpImunidade",
            "tpImunidade é obrigatório na imunidade (tribISSQN = 2) e vedado nos outros casos",
        ),
        (
            trib.tp_imunidade == "0",
            "E0593",  # linha 535
            "tpImunidade",
            "tpImunidade 0 não é aceito nos emissores nacionais",
        ),
        (
            trib.exig_susp is not None and not tributavel,
            "E0585",  # linha 536
            "exigSusp",
            "a suspensão da exigibilidade só vale na operação tributável (tribISSQN = 1)",
        ),
        (
            bm is not None and not tributavel,
            "E0533",  # linha 539
            "BM",
            "o benefício municipal só vale na operação tributável (tribISSQN = 1)",
        ),
        (
            bm is not None and regime == "2",
            "E0534",  # linha 540
            "BM",
            "o MEI não informa benefício municipal",
        ),
        (
            bm is not None and especial,
            "E0535",  # linha 541
            "BM",
            "prestador com regime especial (regEspTrib diferente de 0) não informa benefício municipal",
        ),
        (
            bm is not None and (bm.v_red_bc or ZERO) > Decimal(entrada.valor),
            "E0574",  # linha 550
            "vRedBCBM",
            "a redução do benefício municipal não pode passar do valor do serviço",
        ),
        (
            bm is not None and bm.p_red_bc is not None and bm.p_red_bc <= 0,
            "E0586",  # linha 554
            "pRedBCBM",
            "o percentual de redução do benefício municipal tem de ser maior que 0",
        ),
        (
            retido and not tributavel,
            "E0580",  # linha 556
            "tpRetISSQN",
            "imunidade, exportação e não incidência não admitem retenção do ISSQN (tpRetISSQN = 1)",
        ),
        (
            retido and regime == "2",
            "E0583",  # linha 557
            "tpRetISSQN",
            "o ISSQN do MEI não é retido (tpRetISSQN = 1)",
        ),
        (
            retido and especial,
            "E0588",  # linha 558
            "tpRetISSQN",
            "prestador com regime especial não tem o ISSQN retido (tpRetISSQN = 1)",
        ),
        (
            aliquota is not None and aliquota > ALIQUOTA_MAXIMA,
            "E0595",  # linha 565
            "pAliq",
            "a alíquota do ISSQN não passa de 5%",
        ),
        (
            aliquota is not None and regime == "2",
            "E0600",  # linha 566
            "pAliq",
            "o MEI não informa pAliq",
        ),
        (
            aliquota is not None and not tributavel,
            "E0602",  # linha 567
            "pAliq",
            "imunidade, exportação e não incidência não admitem pAliq",
        ),
        (
            aliquota is not None and especial,
            "E0604",  # linha 568
            "pAliq",
            "prestador com regime especial não informa pAliq",
        ),
        (
            pelo_simples
            and retido
            and (aliquota is None or aliquota < ALIQUOTA_MINIMA_DO_SIMPLES_RETIDO),
            "E0621/E0628",  # linhas 572 e 574
            "pAliq",
            "ME/EPP que apura pelo Simples com ISSQN retido exige pAliq, de no mínimo 1,8%",
        ),
        (
            pelo_simples and not retido and aliquota is not None,
            "E0625/E0631",  # linhas 573 e 575
            "pAliq",
            "ME/EPP que apura pelo Simples sem retenção do ISSQN não informa pAliq",
        ),
    ]


def _federais(entrada: DpsInput) -> list[Regra]:
    """Tributos federais e totais aproximados (linhas 579 a 605).

    `vRetCSLL`, apesar do nome, é a soma das contribuições retidas (PIS, COFINS e CSLL) que `tpRetPisCofins` indica
    (aba do leiaute, linhas 352 e 355): por isso a E0724 o exige em todo tipo diferente de 0 e 2.
    """
    trib = entrada.tributacao
    valor = Decimal(entrada.valor)
    regime = entrada.op_simp_nac_do_emitente
    fed = trib.federais or TributosFederais()
    tp_ret = fed.piscofins.tp_ret if fed.piscofins is not None else None
    base = (fed.piscofins.v_bc if fed.piscofins is not None else None) or ZERO
    achadas: list[Regra] = [
        (
            trib.federais is not None and regime == "2",
            "E0676",  # linha 579
            "tribFed",
            "o MEI não informa tributos federais",
        ),
        (
            base > valor,
            "E0677",  # linha 582
            "vBCPisCofins",
            "a base do PIS/COFINS não pode passar de vServ",
        ),
        (
            tp_ret == "0" and fed.v_ret_csll is not None,
            "E0720",  # linha 590
            "vRetCSLL",
            "tpRetPisCofins 0 (nada retido) não admite vRetCSLL",
        ),
        (
            tp_ret is not None and tp_ret not in NADA_RETIDO and fed.v_ret_csll is None,
            "E0724",  # linha 591
            "vRetCSLL",
            "tpRetPisCofins com contribuição retida exige vRetCSLL, a soma do que ele indica (PIS, COFINS e CSLL)",
        ),
        (
            trib.ind_tot_trib is not None and regime == "3",
            "E0712",  # linha 602
            "indTotTrib",
            "ME/EPP não pode usar indTotTrib: informe pTotTribSN, pTotTrib ou vTotTrib",
        ),
        (
            regime == "1" and (trib.ind_tot_trib is not None or trib.p_tot_trib_sn is not None),
            "E0713",  # linha 603
            "totTrib",
            "o não optante não pode usar indTotTrib nem pTotTribSN: informe pTotTrib ou vTotTrib",
        ),
        (
            regime == "2" and trib.p_tot_trib_sn is not None,
            "E0710",  # linha 605
            "pTotTribSN",
            "o MEI não informa pTotTribSN",
        ),
    ]
    for codigo, tag, retido in (
        ("E0699", "vRetCP", fed.v_ret_cp),  # linha 588
        ("E0700", "vRetIRRF", fed.v_ret_irrf),  # linha 589
        ("E0701", "vRetCSLL", fed.v_ret_csll),  # linha 592
    ):
        motivo = f"{tag} tem de ser maior que zero e menor que vServ"
        achadas.append((retido is not None and not 0 < retido < valor, codigo, tag, motivo))
    # Linhas 595 a 597.
    if trib.v_tot_trib is not None:
        for codigo, tag, total in zip(
            ("E0702", "E0703", "E0704"),
            ("vTotTribFed", "vTotTribEst", "vTotTribMun"),
            trib.v_tot_trib,
            strict=True,
        ):
            achadas.append((total > valor, codigo, tag, f"{tag} não pode passar de vServ"))
    return achadas


def _ibscbs(entrada: DpsInput) -> list[Regra]:
    """Indicador da operação, compra governamental, referências e imóvel (linhas 613 a 627).

    `cIndOp` obrigatório ou vedado (E0859 e E0860) depende da resposta da calculadora do IBS/CBS.
    """
    ibs = entrada.ibscbs
    if ibs is None:
        return []
    codigo, c_ind_op = entrada.c_trib_nac, ibs.c_ind_op or ""
    locacao = ibs.imovel is not None and ibs.imovel.locacao is not None
    return [
        (
            codigo.startswith("9903") and not c_ind_op.startswith("02"),
            "E0902",  # linha 613
            "cIndOp",
            "o subitem 99.03 exige cIndOp 02XXXX",
        ),
        (
            entrada.c_loc_prestacao == AGUAS_MARITIMAS and c_ind_op not in CINDOP_AGUAS_MARITIMAS,
            "E0915",  # linha 614
            "cIndOp",
            "prestação em águas marítimas exige um dos cIndOp 10XXXX que a regra lista",
        ),
        (
            ibs.tp_ente_gov is not None and ibs.tp_oper is None,
            "E0903",  # linha 615
            "tpOper",
            "compra governamental (tpEnteGov) exige tpOper",
        ),
        (
            ibs.tp_oper is not None
            and ibs.tp_ente_gov is None
            and not codigo.startswith(SUBITENS_TP_OPER),
            "E0904",  # linha 616
            "tpOper",
            "tpOper só vale com tpEnteGov ou nos subitens 17.12 e 10.05",
        ),
        (
            ibs.tp_oper in ("2", "3") and not ibs.ref_nfse,
            "E0905",  # linha 617
            "gRefNFSe",
            "tpOper 2 e 3 exigem as NFS-e referenciadas",
        ),
        (
            bool(ibs.ref_nfse) and ibs.tp_oper not in ("2", "3"),
            "E0906",  # linha 618
            "gRefNFSe",
            "gRefNFSe só vale com tpOper 2 ou 3",
        ),
        (
            codigo in SUBITENS_DE_CONSTRUCAO and ibs.imovel is not None,
            "E0931",  # linha 621
            "imovel",
            "os subitens de construção civil informam a obra (serv/obra) e não levam o grupo imovel",
        ),
        (
            c_ind_op in CINDOP_UNIDADE and ibs.imovel is not None and not ibs.imovel.unidades,
            "E0938",  # linha 633
            "gUnidImob",
            "cIndOp 020101, 020201 e 020301 exigem a unidade imobiliária (gUnidImob)",
        ),
        (
            codigo not in SUBITENS_DE_CONSTRUCAO
            and c_ind_op in CINDOP_IMOVEL
            and ibs.imovel is None,
            "E0932",  # linha 622
            "imovel",
            "cIndOp de operação com imóvel exige o grupo imovel",
        ),
        (
            # Linha 624 (E0927) torna o grupo obrigatório no 99.05, seja qual for o cIndOp.
            ibs.imovel is not None
            and c_ind_op not in CINDOP_IMOVEL
            and not codigo.startswith("9905"),
            "E0928",  # linha 623
            "imovel",
            "o grupo imovel só vale com cIndOp de operação com imóvel ou no subitem 99.05",
        ),
        (
            locacao and not codigo.startswith("9903"),
            "E0936",  # linha 626
            "gLocacao",
            "gLocacao só vale no subitem 99.03",
        ),
        (
            codigo.startswith("9903") and ibs.imovel is not None and not locacao,
            "E0937",  # linha 627
            "gLocacao",
            "o subitem 99.03 exige gLocacao",
        ),
    ]


__all__ = ["regras"]
