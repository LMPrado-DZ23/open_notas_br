"""DACTE OS — representação impressa do CT-e OS (modelo 67) a partir do XML autorizado.

Campos e quadros: MOC CT-e 4.00, Anexo II, item 4 ("Correlação dos campos do XML do CT-e OS x DACTE OS"), e,
para o que é comum ao DACTE, os itens 2.4 (chave em onze blocos), 2.12 (folhas adicionais com cabeçalho e
"FOLHA n/N"), 2.18 (QR Code do campo `qrCodCTe`) e 2.20 (texto de homologação). Os rótulos dos códigos
(`tpServ`, `tpCTe`, `respSeg`) são os da documentação do `cteTiposBasico_v4.00.xsd` (`TCTeOS`).

Mesma regra do DACTE: **todo campo sai do XML**; o que não estiver no XML imprime vazio, e os obrigatórios
ausentes são listados no rodapé. Aceita o `cteOSProc` (com protocolo) ou o `CTeOS` sozinho (sai com a marca de
documento sem protocolo). O Anexo II não prevê a partilha com a UF de término (`ICMSUFFim`) nem o IBS/CBS: os dois quadros
são os do DACTE, só quando o XML tem o grupo.

O que fica de fora, e por quê: as medidas e posições exatas dos quadros, que no anexo só existem como figura
(item 6.1); o conteúdo é o do item 4, em leiaute legível e estável, como no DACTE.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.danfe.avisos_do_impresso import registrar_ausentes
from app.danfe.base import ErroRepresentacao
from app.danfe.comum import (
    data_hora_completa,
)
from app.danfe.cte import (
    MODAIS,
    _campo_icms,
    _data,
    _documento,
    _procurar,
    campos_ibs_cbs,
    campos_partilha_icms,
)
from app.danfe.dacte_os_desenho import gerar_dacte_os as desenhar_dacte_os
from app.danfe.formatos import cep as formatar_cep
from app.danfe.formatos import moeda
from app.danfe.mdfe_modais import numero_do_xml
from notasbr.xml_util import local, parse_seguro

#: `ide/tpServ` do `TCTeOS` (documentação do XSD).
TIPOS_SERVICO_OS = {
    "6": "6-Transporte de Pessoas",
    "7": "7-Transporte de Valores",
    "8": "8-Excesso de Bagagem",
}
#: `ide/tpCTe` do `TCTeOS` (documentação do XSD: 0 normal, 1 complementar, 3 substituição).
TIPOS_CTE_OS = {"0": "0-Normal", "1": "1-Complementar", "3": "3-Substituição"}
#: `infCTeNorm/seg/respSeg` do `TCTeOS`.
RESPONSAVEIS_SEGURO = {"4": "4-Emitente do CT-e", "5": "5-Tomador de Serviço"}

_MODAL = "infCte/infCTeNorm/infModal/rodoOS"


@dataclass(slots=True)
class DadosDacteOS:
    chave: str = ""
    protocolo: str = ""
    status: str = ""
    data_autorizacao: str = ""
    numero: str = ""
    serie: str = ""
    modelo: str = ""
    emissao: str = ""
    modal: str = ""
    tipo_cte: str = ""
    tipo_servico: str = ""
    cfop_natureza: str = ""
    natureza: str = ""
    ambiente: str = ""

    emitente_nome: str = ""
    emitente_documento: str = ""
    emitente_ie: str = ""
    emitente_endereco: str = ""
    emitente_bairro: str = ""
    emitente_municipio_uf: str = ""
    emitente_cep: str = ""
    emitente_telefone: str = ""

    inicio: str = ""
    percurso: str = ""
    termino: str = ""

    tomador_nome: str = ""
    tomador_documento: str = ""
    tomador_ie: str = ""
    tomador_endereco: str = ""
    tomador_municipio: str = ""
    tomador_uf: str = ""
    tomador_cep: str = ""
    tomador_pais: str = ""
    tomador_telefone: str = ""

    descricao_servico: str = ""
    quantidade: str = ""
    valor_servico: str = ""
    valor_receber: str = ""
    componentes: list[tuple[str, str]] = field(default_factory=list)

    cst_icms: str = ""
    base_icms: str = ""
    aliquota_icms: str = ""
    valor_icms: str = ""
    reducao_bc_icms: str = ""
    partilha_icms: list[tuple[str, str]] = field(default_factory=list)
    ibs_cbs: list[tuple[str, str]] = field(default_factory=list)
    valor_total_dfe: str = ""
    desoneracao_icms: str = ""
    valor_total_tributos: str = ""

    observacoes: str = ""
    tipo_emissao: str = ""
    dh_cont: str = ""
    justificativa_contingencia: str = ""
    #: (responsável, seguradora, apólice) de cada `seg`.
    seguros: list[tuple[str, str, str]] = field(default_factory=list)

    taf: str = ""
    registro_estadual: str = ""
    placa: str = ""
    renavam: str = ""
    proprietario_documento: str = ""
    proprietario_taf: str = ""
    proprietario_registro_estadual: str = ""

    uso_emissor: str = ""
    reservado_fisco: str = ""
    qr_code: str = ""
    ausentes: list[str] = field(default_factory=list)


def _juntar(*partes: str, separador: str = ", ") -> str:
    return separador.join(parte for parte in partes if parte)


def _filho(pai, nome: str):
    return next((filho for filho in pai if local(filho.tag) == nome), None)


def _infcte(raiz):
    """O `infCte` do CT-e OS: a raiz é o `CTeOS` ou o `cteOSProc` que o contém."""
    documento = raiz if local(raiz.tag) == "CTeOS" else _filho(raiz, "CTeOS")
    inf = _filho(documento, "infCte") if documento is not None else None
    if inf is None:
        raise ErroRepresentacao("o XML não é de CT-e OS: esperado cteOSProc ou CTeOS com infCte")
    return documento, inf


def _textos(compl: list, nome_grupo: str) -> str:
    """`xTexto` de cada `ObsCont`/`ObsFisco` (filhos de `compl`), separados por ponto e vírgula."""
    return "; ".join(
        _procurar(grupo, "xTexto") for grupo in compl if local(grupo.tag) == nome_grupo
    )


def extrair_dacte_os(xml: bytes | str) -> DadosDacteOS:
    """Extrai os campos do DACTE OS (Anexo II, item 4) do `cteOSProc` ou do `CTeOS`."""
    raiz = parse_seguro(xml.encode("utf-8") if isinstance(xml, str) else xml)
    doc, inf = _infcte(raiz)
    identificador = inf.get("Id") or ""
    chave = identificador[3:] if identificador.startswith("CTe") else identificador

    def campo(*caminhos: str) -> str:
        return _procurar(doc, *caminhos)

    ide = "infCte/ide"
    emit = "infCte/emit"
    toma = "infCte/toma"
    percurso = [_procurar(e, "UFPer") for e in inf.iter() if local(e.tag) == "infPercurso"]
    icms = next((g for e in inf.iter() if local(e.tag) == "ICMS" for g in e), None)
    # `compl` é opcional no leiaute: ausente, os quadros de uso livre saem vazios.
    compl = list(inf.iterfind("{*}compl/*"))
    cfop, natureza = campo(f"{ide}/CFOP"), campo(f"{ide}/natOp")
    modal = campo(f"{ide}/modal")
    dados = DadosDacteOS(
        chave=chave,
        protocolo=_procurar(raiz, "protCTe/infProt/nProt"),
        status=_procurar(raiz, "protCTe/infProt/cStat"),
        data_autorizacao=data_hora_completa(_procurar(raiz, "protCTe/infProt/dhRecbto")),
        numero=campo(f"{ide}/nCT"),
        serie=campo(f"{ide}/serie"),
        modelo=campo(f"{ide}/mod"),
        emissao=_data(campo(f"{ide}/dhEmi")),
        modal=MODAIS.get(modal, modal),
        tipo_cte=TIPOS_CTE_OS.get(campo(f"{ide}/tpCTe"), campo(f"{ide}/tpCTe")),
        tipo_servico=TIPOS_SERVICO_OS.get(campo(f"{ide}/tpServ"), campo(f"{ide}/tpServ")),
        cfop_natureza=_juntar(cfop, natureza, separador=" - "),
        natureza=natureza,
        ambiente=campo(f"{ide}/tpAmb"),
        emitente_nome=campo(f"{emit}/xNome", f"{emit}/xFant"),
        emitente_documento=_documento(campo(f"{emit}/CNPJ")),
        emitente_ie=campo(f"{emit}/IE"),
        emitente_endereco=_juntar(
            campo(f"{emit}/enderEmit/xLgr"),
            campo(f"{emit}/enderEmit/nro"),
            campo(f"{emit}/enderEmit/xCpl"),
        ),
        emitente_bairro=campo(f"{emit}/enderEmit/xBairro"),
        emitente_municipio_uf=_juntar(
            campo(f"{emit}/enderEmit/xMun"), campo(f"{emit}/enderEmit/UF"), separador="/"
        ),
        emitente_cep=formatar_cep(campo(f"{emit}/enderEmit/CEP")),
        emitente_telefone=campo(f"{emit}/enderEmit/fone"),
        inicio=_juntar(campo(f"{ide}/UFIni"), campo(f"{ide}/xMunIni"), separador=" - "),
        percurso=", ".join(percurso),
        termino=_juntar(
            campo(f"{ide}/UFFim"),
            campo(f"{ide}/cMunFim"),
            campo(f"{ide}/xMunFim"),
            separador=" - ",
        ),
        tomador_nome=campo(f"{toma}/xNome", f"{toma}/xFant"),
        tomador_documento=_documento(campo(f"{toma}/CNPJ", f"{toma}/CPF")),
        tomador_ie=campo(f"{toma}/IE"),
        tomador_endereco=_juntar(
            campo(f"{toma}/enderToma/xLgr"),
            campo(f"{toma}/enderToma/nro"),
            campo(f"{toma}/enderToma/xCpl"),
            campo(f"{toma}/enderToma/xBairro"),
        ),
        tomador_municipio=campo(f"{toma}/enderToma/xMun"),
        tomador_uf=campo(f"{toma}/enderToma/UF"),
        tomador_cep=formatar_cep(campo(f"{toma}/enderToma/CEP")),
        tomador_pais=campo(f"{toma}/enderToma/xPais"),
        tomador_telefone=campo(f"{toma}/fone"),
        descricao_servico=campo("infCte/infCTeNorm/infServico/xDescServ"),
        quantidade=numero_do_xml(campo("infCte/infCTeNorm/infServico/infQ/qCarga")),
        valor_servico=moeda(campo("infCte/vPrest/vTPrest")),
        valor_receber=moeda(campo("infCte/vPrest/vRec")),
        cst_icms=_campo_icms(icms, "CST"),
        base_icms=moeda(_campo_icms(icms, "vBC", "vBCSTRet", "vBCOutraUF")),
        aliquota_icms=_campo_icms(icms, "pICMS", "pICMSSTRet", "pICMSOutraUF"),
        valor_icms=moeda(_campo_icms(icms, "vICMS", "vICMSSTRet", "vICMSOutraUF")),
        reducao_bc_icms=_campo_icms(icms, "pRedBC", "pRedBCOutraUF"),
        observacoes=campo("infCte/compl/xObs"),
        tipo_emissao=campo(f"{ide}/tpEmis"),
        dh_cont=campo(f"{ide}/dhCont"),
        justificativa_contingencia=campo(f"{ide}/xJust"),
        seguros=[
            (
                RESPONSAVEIS_SEGURO.get(_procurar(seg, "respSeg"), _procurar(seg, "respSeg")),
                _procurar(seg, "xSeg"),
                _procurar(seg, "nApol"),
            )
            for seg in inf.iterfind("{*}infCTeNorm/{*}seg")
        ],
        taf=campo(f"{_MODAL}/TAF"),
        registro_estadual=campo(f"{_MODAL}/NroRegEstadual"),
        placa=campo(f"{_MODAL}/veic/placa"),
        renavam=campo(f"{_MODAL}/veic/RENAVAM"),
        proprietario_documento=_documento(
            campo(f"{_MODAL}/veic/prop/CPF", f"{_MODAL}/veic/prop/CNPJ")
        ),
        proprietario_taf=campo(f"{_MODAL}/veic/prop/TAF"),
        proprietario_registro_estadual=campo(f"{_MODAL}/veic/prop/NroRegEstadual"),
        uso_emissor=_textos(compl, "ObsCont"),
        reservado_fisco=_textos(compl, "ObsFisco"),
        qr_code=campo("infCTeSupl/qrCodCTe"),
        # Só os `Comp` de `vPrest`: o `infGTVe` também tem `Comp`, com outro significado.
        componentes=[
            (_procurar(comp, "xNome"), moeda(_procurar(comp, "vComp")))
            for comp in inf.iterfind("{*}vPrest/{*}Comp")
        ],
    )
    imp = next(inf.iterfind("{*}imp"), None)
    if imp is not None:
        dados.partilha_icms = campos_partilha_icms(imp)
        dados.ibs_cbs = campos_ibs_cbs(imp)
        dados.valor_total_dfe = moeda(_procurar(imp, "vTotDFe"))
        dados.valor_total_tributos = moeda(_procurar(imp, "vTotTrib"))
    deson = _campo_icms(icms, "vICMSDeson")
    if deson:
        dados.desoneracao_icms = f"{moeda(deson)} (cBenef {_campo_icms(icms, 'cBenef')})"
    obrigatorios = {
        "chave": dados.chave,
        "numero": dados.numero,
        "emitente_nome": dados.emitente_nome,
        "tomador_nome": dados.tomador_nome,
        "valor_servico": dados.valor_servico,
        "protocolo": dados.protocolo,
        "qr_code": dados.qr_code,
    }
    dados.ausentes = [nome for nome, valor in obrigatorios.items() if not valor]
    return dados


def gerar_dacte_os(dados: DadosDacteOS) -> bytes:
    """Gera o DACTE OS em PDF no modelo do Anexo II (A4 retrato)."""
    registrar_ausentes(dados.ausentes)
    return desenhar_dacte_os(dados)


__all__ = ["DadosDacteOS", "extrair_dacte_os", "gerar_dacte_os"]
