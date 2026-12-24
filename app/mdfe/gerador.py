"""Gerador de XML de MDF-e 3.00, validado contra o schema oficial.

Mesmo desenho do CT-e: `gerar()` monta na ordem extraída do `xs:sequence`; `gerar_assinado()`
assina e valida. O MDF-e só é válido assinado.

Escopo: modal rodoviário (`rodo`), emissão normal, os três tipos de emitente (`tpEmit` informado pelo cliente:
1 prestador de serviço de transporte, 2 transportador de carga própria, 3 prestador que emitirá CT-e
globalizado). Emissão normal (tpEmis 1) e contingência off-line (tpEmis 2, MOC 3.00b §11: mesmo leiaute, `tpEmis`
na chave e `sign` no QR Code). Outros modais ficam para quando houver caso real.

Os grupos do documento fora do modal (`tpTransp`, `infPercurso`, `infCTe`, `seg`, `prodPred`) e as regras do MOC que
os ligam ao tipo de emitente estão em `app.mdfe.documento`. Os totalizadores `qCTe`/`qNFe` saem contados dos
documentos relacionados (regra F51, rejeição 667).

O modal sai completo (`app.mdfe.rodoviario`): veículo de tração com condutores, reboques, `infANTT` e lacres, tudo
do pedido, conferido nas regras do MOC antes de montar e validado no `mdfeModalRodoviario_v3.00.xsd` depois de
assinar (`app.mdfe.validar`). O `mdfe_v3.00.xsd` sozinho não desce no modal.

`infMDFeSupl/qrCodMDFe` (regra F114, rejeição 480; MOC 3.00b §9.2.1 e §9.4) entra depois de `infMDFe` e antes
da assinatura, com a URL da página oficial da SVRS e o mesmo `tpAmb` do `ide`.

O ambiente (`tpAmb`, 1 produção / 2 homologação) é **entrada explícita** (`DadosMDFe.ambiente`), dada por quem
também escolhe o endpoint e grava o documento — nunca constante deste módulo: uma emissão de produção que
declarasse homologação seria rejeitada pelo autorizador (regra de ambiente do MOC) depois de queimar número.
Valor fora de "1"/"2" é recusado antes de montar e de assinar. A chave de acesso não carrega o ambiente (cUF,
AAMM, CNPJ, modelo, série, número, tpEmis, cMDF e DV — MOC 3.00b, chave de acesso), então não há o que conferir
nela; o `ide` e o QR Code saem do mesmo valor.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

from lxml import etree

from app.contingencia.assinatura import assinar_chave
from app.core.fiscal import dh_emi
from app.mdfe import documento, qrcode, rodoviario, validar
from app.nfe.responsavel_tecnico import ResponsavelTecnico
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, ChaveAcesso, exigir_chave_numerica, forma_chave
from notasbr.erros import ChaveInvalida

NS = "http://www.portalfiscal.inf.br/mdfe"
VERSAO = "3.00"
AMBIENTES = ("1", "2")


def _sub(pai, tag, texto=None):
    el = etree.SubElement(pai, tag)
    if texto is not None:
        el.text = str(texto)
    return el


def _opcional(pai, tag, texto):
    if texto is not None:
        _sub(pai, tag, texto)


@dataclass(frozen=True, slots=True)
class Emitente:
    cnpj: str
    nome: str
    ie: str
    municipio_ibge: str
    municipio: str
    uf: str
    logradouro: str = "RUA A"
    numero: str = "S/N"
    bairro: str = "CENTRO"
    nome_fantasia: str | None = None
    complemento: str | None = None
    cep: str | None = None
    fone: str | None = None
    email: str | None = None


@dataclass(frozen=True, slots=True)
class MunicipioCarregamento:
    codigo_ibge: str
    nome: str


@dataclass(frozen=True, slots=True)
class Descarga:
    """`infMunDescarga`: onde a carga será descarregada, e quais CT-e e NF-e vão para lá.

    Qual dos dois o MDF-e relaciona depende do tipo de emitente (MOC, regras F14 a F16): CT-e para o prestador de
    serviço de transporte, NF-e para o carga própria e para quem emitirá CT-e globalizado.
    """

    codigo_ibge: str
    nome: str
    chaves_nfe: tuple[str, ...] = ()
    chaves_cte: tuple[str, ...] = ()
    #: CT-e com o que a chave sozinha não diz (`indPrestacaoParcial`); saem depois de `chaves_cte`.
    conhecimentos: tuple[documento.Conhecimento, ...] = ()

    @property
    def quantidade_cte(self) -> int:
        return len(self.chaves_cte) + len(self.conhecimentos)


@dataclass(frozen=True, slots=True)
class DadosMDFe:
    numero: int
    serie: int
    chave: str
    emitente: Emitente
    uf_inicio: str
    uf_fim: str
    municipios_carregamento: tuple[MunicipioCarregamento, ...]
    valor_carga: Decimal
    #: `tot/qCarga`, na unidade de `unidade_carga`.
    peso: Decimal
    data_emissao: datetime
    descargas: tuple[Descarga, ...]
    #: `tpAmb`: "1" produção, "2" homologação. Vai no `ide` e no QR Code.
    ambiente: str
    #: `infModal/rodo`: veículo de tração e condutores são obrigatórios no leiaute; nada tem valor padrão.
    modal_rodoviario: rodoviario.ModalRodoviario
    #: `tpEmit`: 1 prestador, 2 carga própria, 3 CT-e globalizado. Obrigatório no leiaute e sem valor padrão.
    tipo_emitente: str
    #: `tpTransp` (1 ETC, 2 TAC, 3 CTC): só com proprietário do veículo de tração (F18 a F20).
    tipo_transportador: str | None = None
    #: `infPercurso/UFPer`: UFs entre a de início e a de fim, na ordem da viagem (até 25).
    ufs_percurso: tuple[str, ...] = ()
    seguros: tuple[documento.Seguro, ...] = ()
    produto_predominante: documento.ProdutoPredominante | None = None
    #: `tpEmis`: 1 normal, 2 contingência off-line (MOC 3.00b §11). Tem de ser o mesmo da chave de acesso.
    tipo_emissao: str = "1"
    #: `sign` do QR Code em contingência (RSA-SHA1 da chave); `gerar_assinado` o produz com o certificado.
    sign_qrcode: str | None = None
    #: `infRespTec` do tenant (V7 §10.10). `None` = tenant sem os dados: o grupo não sai. Nunca leva CSRT.
    responsavel_tecnico: ResponsavelTecnico | None = None
    #: `tot/cUnid`: 01 KG, 02 TON.
    unidade_carga: str = "01"
    #: `lacres/nLacre` do documento; os do veículo são do modal (`lacRodo`).
    lacres: tuple[str, ...] = ()
    #: `ide/indCarregaPosterior`: os documentos entram depois, pelo evento 110115 (MOC 3.00b §2.1.9).
    carregamento_posterior: bool = False


def _conferir_documento(dados: DadosMDFe) -> None:
    """Regras do MOC do documento (`app.mdfe.documento`) e do modal (`app.mdfe.rodoviario`), antes de montar."""
    chaves_cte = sum(d.quantidade_cte for d in dados.descargas)
    chaves_nfe = sum(len(d.chaves_nfe) for d in dados.descargas)
    if dados.carregamento_posterior:
        documento.conferir_carregamento_posterior(
            dados.tipo_emitente,
            uf_inicio=dados.uf_inicio,
            uf_fim=dados.uf_fim,
            carregamento=[m.codigo_ibge for m in dados.municipios_carregamento],
            descarregamento=[d.codigo_ibge for d in dados.descargas],
            documentos=chaves_cte + chaves_nfe,
        )
    interestadual = dados.uf_inicio != dados.uf_fim
    ctes: list[str] = []
    nfes: list[str] = []
    for descarga in dados.descargas:
        if not interestadual:
            ctes, nfes = [], []
        chaves_da_descarga = [*descarga.chaves_cte, *(c.chave for c in descarga.conhecimentos)]
        documento.conferir_vinculados(
            chaves_da_descarga, modelo="57", emissao=dados.data_emissao, repeticao_no_mdfe=ctes
        )
        documento.conferir_vinculados(
            list(descarga.chaves_nfe),
            modelo="55",
            emissao=dados.data_emissao,
            repeticao_no_mdfe=nfes,
        )
        for conhecimento in descarga.conhecimentos:
            documento.conferir_prestacao_parcial(conhecimento, emissao=dados.data_emissao)
    documento.conferir_tipo_emitente(
        dados.tipo_emitente,
        uf_inicio=dados.uf_inicio,
        uf_fim=dados.uf_fim,
        chaves_cte=chaves_cte,
        chaves_nfe=chaves_nfe,
    )
    modal = dados.modal_rodoviario
    proprietario = modal.veiculo_tracao.proprietario
    documento.conferir_tipo_transportador(
        dados.tipo_transportador,
        cpf_proprietario=proprietario.cpf if proprietario else None,
        cnpj_proprietario=proprietario.cnpj if proprietario else None,
    )
    prestador = documento.exige_regras_de_prestador(dados.tipo_emitente, dados.tipo_transportador)
    rodoviario.conferir(
        modal,
        cnpj_emitente=dados.emitente.cnpj,
        uf_inicio=dados.uf_inicio,
        uf_fim=dados.uf_fim,
        data_emissao=dados.data_emissao.date(),
        tipo_emitente=dados.tipo_emitente,
        regras_de_prestador=prestador,
    )
    documento.conferir_seguros(dados.tipo_emitente, dados.seguros)
    antt = modal.antt
    documento.conferir_produto(
        dados.produto_predominante,
        regras_de_prestador=prestador,
        documentos=chaves_cte + chaves_nfe,
        tem_pagamento=bool(antt and antt.pagamentos),
    )
    documento.conferir_contratante_e_ciot(
        regras_de_prestador=prestador,
        responsaveis_ciot=len(antt.ciots) if antt else 0,
        pagadores_vale_pedagio=sum(
            1
            for dispositivo in (
                antt.vale_pedagio.dispositivos if antt and antt.vale_pedagio else ()
            )
            if dispositivo.cnpj_pagador or dispositivo.cpf_pagador
        ),
        contratantes=len(antt.contratantes) if antt else 0,
    )


#: Pacote cujo `infMDFe/@Id` ainda é só numérico.
LEIAUTE_ID_NUMERICO = (
    "do MDF-e 3.00 (PL_MDFe_300b_NT012025_1.05, infMDFe/@Id em mdfeTiposBasico_v3.00.xsd)"
)


def gerar(dados: DadosMDFe) -> etree._Element:
    if dados.ambiente not in AMBIENTES:
        raise ValueError(
            f"ambiente do MDF-e precisa ser '1' (produção) ou '2' (homologação): {dados.ambiente!r}"
        )
    if not forma_chave(dados.chave):
        raise ValueError(MENSAGEM_CHAVE_INVALIDA)
    try:
        chave = ChaveAcesso.parse(dados.chave)
    except ChaveInvalida as exc:
        raise ValueError("chave de MDF-e inválida: dígito verificador ou formato") from exc
    if chave.modelo != "58":
        raise ValueError("chave de MDF-e deve usar modelo 58")
    if chave.serie_int != dados.serie or chave.numero_int != dados.numero:
        raise ValueError("série/número do MDF-e divergem da chave de acesso")
    if chave.cnpj != dados.emitente.cnpj:
        raise ValueError("CNPJ do emitente diverge da chave de acesso")
    # O `TChMDFe` e o `TCnpj` do MDF-e 3.00 já aceitam letras, mas o `infMDFe/@Id` do `mdfeTiposBasico_v3.00.xsd`
    # continua `MDFe[0-9]{44}` em todos os pacotes oficiais do repositório (PL_MDFe_300b_NT012025 1.03 e 1.05):
    # emitente com CNPJ alfanumérico não gera MDF-e válido até sair leiaute novo. Como o emitente é o CNPJ da
    # chave, a vigência por data não chega a se aplicar. `CnpjAlfanumericoNaoAceito` é `ValueError`; a rota a
    # converte em 422 `CNPJ_ALFANUMERICO_NAO_ACEITO`.
    exigir_chave_numerica(dados.chave, leiaute=LEIAUTE_ID_NUMERICO)
    if chave.tp_emis != dados.tipo_emissao:
        raise ValueError(
            f"tpEmis da chave ({chave.tp_emis}) diverge da forma de emissão ({dados.tipo_emissao}): "
            "o tpEmis faz parte da chave (MOC 3.00b §11.2)"
        )
    if not dados.descargas:
        raise ValueError("MDF-e exige ao menos um município de descarga (infMunDescarga)")
    sem_documento = [d.nome for d in dados.descargas if not d.quantidade_cte and not d.chaves_nfe]
    if sem_documento and not dados.carregamento_posterior:
        # MOC, regra F26 (rejeição 616): cada município de descarga com ao menos um DF-e vinculado.
        raise ValueError(
            "MDF-e exige ao menos uma chave de CT-e ou de NF-e em cada município de descarga "
            f"(regra F26): {', '.join(sem_documento)}"
        )
    if not dados.municipios_carregamento:
        raise ValueError("MDF-e exige ao menos um município de carregamento")
    _conferir_documento(dados)

    raiz = etree.Element("MDFe", nsmap={None: NS})
    inf = _sub(raiz, "infMDFe")
    inf.set("Id", f"MDFe{dados.chave}")
    inf.set("versao", VERSAO)

    ide = _sub(inf, "ide")
    _sub(ide, "cUF", dados.emitente.municipio_ibge[:2])
    _sub(ide, "tpAmb", dados.ambiente)
    _sub(ide, "tpEmit", dados.tipo_emitente)
    if dados.tipo_transportador is not None:
        _sub(ide, "tpTransp", dados.tipo_transportador)
    _sub(ide, "mod", "58")
    _sub(ide, "serie", dados.serie)
    _sub(ide, "nMDF", dados.numero)
    _sub(ide, "cMDF", dados.chave[35:43])
    _sub(ide, "cDV", dados.chave[-1])
    _sub(ide, "modal", "1")  # 1 = rodoviário
    _sub(ide, "dhEmi", dh_emi(dados.data_emissao))
    _sub(ide, "tpEmis", dados.tipo_emissao)
    _sub(ide, "procEmi", "0")
    _sub(ide, "verProc", "open-notas-br")
    _sub(ide, "UFIni", dados.uf_inicio)
    _sub(ide, "UFFim", dados.uf_fim)
    for municipio in dados.municipios_carregamento:
        carrega = _sub(ide, "infMunCarrega")
        _sub(carrega, "cMunCarrega", municipio.codigo_ibge)
        _sub(carrega, "xMunCarrega", municipio.nome)
    for uf_percurso in dados.ufs_percurso:
        _sub(_sub(ide, "infPercurso"), "UFPer", uf_percurso)
    if dados.carregamento_posterior:
        _sub(ide, "indCarregaPosterior", "1")

    emi = _sub(inf, "emit")
    _sub(emi, "CNPJ", dados.emitente.cnpj)
    _sub(emi, "IE", dados.emitente.ie)
    _sub(emi, "xNome", dados.emitente.nome)
    _opcional(emi, "xFant", dados.emitente.nome_fantasia)
    ender = _sub(emi, "enderEmit")
    _sub(ender, "xLgr", dados.emitente.logradouro)
    _sub(ender, "nro", dados.emitente.numero)
    _opcional(ender, "xCpl", dados.emitente.complemento)
    _sub(ender, "xBairro", dados.emitente.bairro)
    _sub(ender, "cMun", dados.emitente.municipio_ibge)
    _sub(ender, "xMun", dados.emitente.municipio)
    _opcional(ender, "CEP", dados.emitente.cep)
    _sub(ender, "UF", dados.emitente.uf)
    _opcional(ender, "fone", dados.emitente.fone)
    _opcional(ender, "email", dados.emitente.email)

    inf_modal = _sub(inf, "infModal")
    inf_modal.set("versaoModal", VERSAO)
    rodoviario.montar(inf_modal, dados.modal_rodoviario)

    inf_doc = _sub(inf, "infDoc")
    for descarga in dados.descargas:
        mun = _sub(inf_doc, "infMunDescarga")
        _sub(mun, "cMunDescarga", descarga.codigo_ibge)
        _sub(mun, "xMunDescarga", descarga.nome)
        # Ordem do XSD dentro de `infMunDescarga`: `infCTe` antes de `infNFe`.
        conhecimentos = (
            *(documento.Conhecimento(chave) for chave in descarga.chaves_cte),
            *descarga.conhecimentos,
        )
        for conhecimento in conhecimentos:
            inf_cte = _sub(mun, "infCTe")
            _sub(inf_cte, "chCTe", conhecimento.chave)
            if conhecimento.nfes_parciais:
                _sub(inf_cte, "indPrestacaoParcial", "1")
            for chave_nfe in conhecimento.nfes_parciais:
                _sub(_sub(inf_cte, "infNFePrestParcial"), "chNFe", chave_nfe)
        for chave_nfe in descarga.chaves_nfe:
            _sub(_sub(mun, "infNFe"), "chNFe", chave_nfe)

    # `seg` e `prodPred` ficam entre `infDoc` e `tot` na `xs:sequence` de `infMDFe`.
    documento.montar_seguros(inf, dados.seguros)
    documento.montar_produto(inf, dados.produto_predominante)

    tot = _sub(inf, "tot")
    # F51 (rejeição 667): os totalizadores contam os documentos relacionados.
    quantidade_cte = sum(d.quantidade_cte for d in dados.descargas)
    quantidade_nfe = sum(len(d.chaves_nfe) for d in dados.descargas)
    if quantidade_cte:
        _sub(tot, "qCTe", quantidade_cte)
    if quantidade_nfe:
        _sub(tot, "qNFe", quantidade_nfe)
    _sub(tot, "vCarga", f"{dados.valor_carga:.2f}")
    _sub(tot, "cUnid", dados.unidade_carga)
    _sub(tot, "qCarga", f"{dados.peso:.4f}")

    for lacre in dados.lacres:
        _sub(_sub(inf, "lacres"), "nLacre", lacre)

    # `infRespTec` depois de `autXML` e `infAdic`; `hashCSRT` sem cálculo definido para o MDF-e.
    if dados.responsavel_tecnico is not None:
        resp = _sub(inf, "infRespTec")
        for tag, valor in dados.responsavel_tecnico.campos_sem_csrt().items():
            _sub(resp, tag, valor)

    # Regra F114 (rejeição 480): `infMDFeSupl` depois de `infMDFe`, antes da assinatura (MOC §9.2.1 e §9.4).
    # O mesmo `tpAmb` do `ide`.
    supl = _sub(raiz, "infMDFeSupl")
    _sub(
        supl,
        "qrCodMDFe",
        qrcode.montar(chave=dados.chave, ambiente=dados.ambiente, sign=dados.sign_qrcode),
    )

    return raiz


def gerar_assinado(dados: DadosMDFe, certificado) -> bytes:
    """Gera, assina e **valida**. Caminho a usar em produção."""
    from app.nfe.assinatura import assinar_nfe

    if dados.tipo_emissao == qrcode.EMISSAO_CONTINGENCIA:
        # O `sign` é do mesmo certificado que assina o MDF-e (MOC 3.00b §9.2.2).
        dados = replace(dados, sign_qrcode=assinar_chave(dados.chave, certificado))
    xml = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(gerar(dados))
    assinado = assinar_nfe(xml, certificado)
    validar(assinado)
    return assinado
