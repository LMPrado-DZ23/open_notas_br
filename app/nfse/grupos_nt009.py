"""Grupos do pedido (`/v1/emissoes` e a substituição) para a DPS (`app/nfse/dps.py`): os da NT 009 e o de obra.

O pedido fica gravado em `Invoice.payload`; a emissão lê os grupos de lá, na mesma forma do contrato
(`GruposNt009In`), e monta as estruturas da DPS. Forma de cada campo é do contrato (pydantic, com os domínios do
XSD); as regras entre campos (um documento por `docAjusteBC`, CIB **ou** endereço, fórmulas do 99.05, `cMun` do
evento só em 12.13 e 17.10, limite do 1.02) são da montagem da DPS, que recusa com `ErroDps`.
"""

from __future__ import annotations

from typing import Any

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
    EnderecoExteriorSimples,
    EnderecoImovel,
    EnderecoSimples,
    Imovel,
    LocacaoImovel,
    Obra,
    Tomador,
    UnidadeImobiliaria,
)
from app.nfse.schemas import (
    AjusteBCIn,
    AtividadeEventoIn,
    CondominiosIn,
    DocumentoAjusteBCIn,
    EnderecoEventoIn,
    GruposNt009In,
    ImovelIn,
    ObraIn,
)

SEM_GRUPOS_NO_RPS = (
    "rota municipal ABRASF 2.04: ajuste_bc, atividade_evento, obra, imovel, bens_moveis e condominios são grupos da "
    "DPS nacional e o RPS do município não os tem"
)


class GruposSemIbscbs(ValueError):
    """`imovel`, `bens_moveis` ou `condominios` sem o grupo IBS/CBS na configuração fiscal."""


def do_payload(payload: dict[str, Any] | None) -> GruposNt009In:
    """Os grupos gravados no pedido; pedido anterior ao contrato (sem as chaves) não tem nenhum."""
    dados = payload or {}
    return GruposNt009In.model_validate(
        {nome: dados.get(nome) for nome in GruposNt009In.model_fields}
    )


def _documento(doc: DocumentoAjusteBCIn) -> DocumentoAjusteBC:
    return DocumentoAjusteBC(
        tp_ajuste=doc.tp_ajuste,
        v_tot_doc=doc.v_tot_doc,
        v_ajuste_aplic=doc.v_ajuste_aplic,
        dfe_nacional=None
        if doc.dfe_nacional is None
        else DfeNacional(
            tipo_chave=doc.dfe_nacional.tipo_chave,
            chave=doc.dfe_nacional.chave,
            x_tipo_chave=doc.dfe_nacional.x_tipo_chave,
        ),
        doc_fiscal_outro=None
        if doc.doc_fiscal_outro is None
        else DocFiscalOutro(
            c_mun=doc.doc_fiscal_outro.c_mun,
            numero=doc.doc_fiscal_outro.numero,
            descricao=doc.doc_fiscal_outro.descricao,
        ),
        doc_outro=None
        if doc.doc_outro is None
        else DocOutro(numero=doc.doc_outro.numero, descricao=doc.doc_outro.descricao),
        x_tp_ajuste=doc.x_tp_ajuste,
        dt_emi_doc=doc.dt_emi_doc,
        dt_comp_doc=doc.dt_comp_doc,
        fornecedor=None
        if doc.fornecedor is None
        else Tomador(nome=doc.fornecedor.nome, documento=doc.fornecedor.documento),
    )


def _ajuste_bc(ajuste: AjusteBCIn) -> AjusteBC:
    return AjusteBC(
        p_ajuste_issqn=ajuste.p_ajuste_issqn,
        v_ajuste_issqn=ajuste.v_ajuste_issqn,
        documentos=[_documento(doc) for doc in ajuste.documentos],
        v_ajuste_ibscbs_comext=ajuste.v_ajuste_ibscbs_comext,
    )


def _endereco(end: EnderecoEventoIn | None) -> EnderecoSimples | None:
    if end is None:
        return None
    return EnderecoSimples(
        logradouro=end.logradouro,
        numero=end.numero,
        bairro=end.bairro,
        cep=end.cep,
        exterior=None
        if end.exterior is None
        else EnderecoExteriorSimples(
            codigo_postal=end.exterior.codigo_postal,
            cidade=end.exterior.cidade,
            estado_provincia=end.exterior.estado_provincia,
        ),
        complemento=end.complemento,
    )


def _obra(obra: ObraIn) -> Obra:
    return Obra(
        c_obra=obra.c_obra,
        c_cib=obra.c_cib,
        endereco=_endereco(obra.endereco),
        insc_imob_fisc=obra.insc_imob_fisc,
    )


def _atividade(evento: AtividadeEventoIn) -> AtividadeEvento:
    return AtividadeEvento(
        nome=evento.nome,
        dt_ini=evento.dt_ini,
        dt_fim=evento.dt_fim,
        c_mun=evento.c_mun,
        id_atv_evt=evento.id_atv_evt,
        endereco=_endereco(evento.endereco),
    )


def _imovel(imovel: ImovelIn) -> Imovel:
    loc = imovel.locacao
    return Imovel(
        c_mun=imovel.c_mun,
        locacao=None
        if loc is None
        else LocacaoImovel(
            p_copropriedade=loc.p_copropriedade,
            v_tot_oper=loc.v_tot_oper,
            v_desc_incond_tot=loc.v_desc_incond_tot,
            v_desc_cond_tot=loc.v_desc_cond_tot,
            d_venc_orig=loc.d_venc_orig,
        ),
        unidades=[
            UnidadeImobiliaria(
                c_cib=unidade.c_cib,
                endereco=None
                if unidade.endereco is None
                else EnderecoImovel(
                    cep=unidade.endereco.cep,
                    logradouro=unidade.endereco.logradouro,
                    numero=unidade.endereco.numero,
                    complemento=unidade.endereco.complemento,
                    bairro=unidade.endereco.bairro,
                ),
                insc_imob_fisc=unidade.insc_imob_fisc,
                ajustes=[
                    AjusteLocacaoImovel(
                        tp_ajuste=ajuste.tp_ajuste, valor=ajuste.valor, descricao=ajuste.descricao
                    )
                    for ajuste in unidade.ajustes
                ],
            )
            for unidade in imovel.unidades
        ],
    )


def _condominios(condominios: CondominiosIn) -> Condominios:
    return Condominios(
        d_venc_orig=condominios.d_venc_orig,
        cobrancas=[
            CobrancaCondominio(
                tp_cobranca=cobranca.tp_cobranca,
                valor=cobranca.valor,
                descricao=cobranca.descricao,
                detalhes=[
                    DetalheCobrancaCondominio(
                        tp_detalhe=detalhe.tp_detalhe,
                        valor=detalhe.valor,
                        descricao=detalhe.descricao,
                    )
                    for detalhe in cobranca.detalhes
                ],
            )
            for cobranca in condominios.cobrancas
        ],
        descontos=[
            DescontoCondominio(
                tp_desconto=desconto.tp_desconto, descricao=desconto.descricao, valor=desconto.valor
            )
            for desconto in condominios.descontos
        ],
    )


def aplicar(entrada: DpsInput, grupos: GruposNt009In) -> None:
    """Põe os grupos na DPS. Os do IBS/CBS exigem o grupo IBS/CBS montado da configuração."""
    if grupos.ajuste_bc is not None:
        entrada.ajuste_bc = _ajuste_bc(grupos.ajuste_bc)
    if grupos.obra is not None:
        entrada.obra = _obra(grupos.obra)
    if grupos.atividade_evento is not None:
        entrada.atv_evento = _atividade(grupos.atividade_evento)
    do_ibscbs = (
        grupos.imovel is not None or bool(grupos.bens_moveis) or grupos.condominios is not None
    )
    if not do_ibscbs:
        return
    if entrada.ibscbs is None:
        raise GruposSemIbscbs(
            "imovel, bens_moveis e condominios ficam no grupo IBS/CBS da DPS: informe c_nbs, c_ind_op e "
            "c_class_trib na configuração fiscal (PUT /v1/me/config-fiscal) antes de enviá-los"
        )
    entrada.ibscbs.imovel = None if grupos.imovel is None else _imovel(grupos.imovel)
    entrada.ibscbs.bens_moveis = [
        BemMovel(ncm=bem.ncm, descricao=bem.descricao, quantidade=bem.quantidade)
        for bem in grupos.bens_moveis or []
    ]
    entrada.ibscbs.condominios = (
        None if grupos.condominios is None else _condominios(grupos.condominios)
    )
