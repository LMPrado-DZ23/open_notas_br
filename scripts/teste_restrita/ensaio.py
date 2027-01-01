"""Ensaio: o caminho inteiro da NFS-e 1.02 com o certificado de verdade, sem enviar nada a ninguém.

Usa as mesmas funções da emissão do motor (rota, conferência do pedido, montagem, assinatura, XSD, PDF). O que só o
sistema do governo decide (cadastro, convênio, parametrização da cidade) fica de fora, e o relatório diz isso.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

from app.certificates.cofre import CertificadoA1
from app.core.config import Settings
from app.core.xml_seguro import ler_xml_externo
from app.danfse.service import gerar_do_xml
from app.db.models.invoice import Invoice
from app.nfse import pedido_v2
from app.nfse.constants import FUSO_BR
from app.nfse.dps import DpsInput, Substituicao, dps_para_bytes, extrair_id
from app.nfse.evento import PedidoCancelamento, assinar_pedido_evento, construir_pedido_evento
from app.nfse.eventos_tipos import conferir_no_xsd
from app.nfse.nota_simulada import ano_mes_da_dps, chave_simulada, nfse_da_dps
from app.nfse.servico import RegraDpsRecusada, decidir_rota_da_emissao, entrada_da_dps
from app.nfse.signer import assinar_dps, exigir_assinatura_valida

from scripts.teste_restrita import certificado as certificados
from scripts.teste_restrita.conversa import Parada
from scripts.teste_restrita.dados import (
    AMBIENTE,
    DESCRICAO,
    DESCRICAO_SUBSTITUTA,
    LEIAUTE,
    Respostas,
    configuracao,
    conteudo,
)
from scripts.teste_restrita.relatorio import Relatorio

TP_AMB_HOMOLOGACAO = "2"
MOTIVO = "Teste do sistema emissor em producao restrita"
AVISO_REVOGACAO = (
    "não conferida: a consulta usa a rede, que está fechada no ensaio. Ela acontece antes do envio"
)


def exigir_homologacao(xml: bytes) -> None:
    """O XML diz homologação (`tpAmb` 2) e leiaute 1.02; qualquer outra coisa para o roteiro."""
    raiz = ler_xml_externo(xml)
    ambientes = [no.text for no in raiz.iter("{*}tpAmb")]
    if ambientes != [TP_AMB_HOMOLOGACAO]:
        raise Parada("o XML não é de homologação (tpAmb 2)", codigo="AMBIENTE")
    if raiz.get("versao") != LEIAUTE.value:
        raise Parada(f"o XML não está no leiaute {LEIAUTE.value}", codigo="LEIAUTE")


def ensaiar(
    respostas: Respostas,
    certificado: CertificadoA1,
    conf: Settings,
    relatorio: Relatorio,
    pasta: Path,
) -> None:
    """Uma etapa por linha do relatório. A primeira que falha para o ensaio (`Parada` ou o erro do motor)."""
    resumo = certificados.conferir(certificado, conf)
    relatorio.anotar("Certificado", "PASSOU", detalhe=resumo)
    relatorio.anotar("Revogação do certificado", "NÃO CONFERIDA", detalhe=AVISO_REVOGACAO)

    cnpj = str(certificado.cnpj)
    agora = datetime.now(FUSO_BR)
    config = configuracao(respostas, serie="1")
    pedido = conteudo(respostas, cnpj=cnpj, competencia=agora.date())
    regime = pedido_v2.regime(pedido)
    try:
        rota = decidir_rota_da_emissao(
            config, agora.date(), agora.date(), declarado=regime, pedida="nacional"
        ).decisao
    except RegraDpsRecusada as exc:
        raise Parada(
            f"{respostas.cidade} usa o emissor próprio da prefeitura: empresa fora do Simples não emite pelo nacional",
            codigo=exc.regra,
        ) from exc
    if not rota.permitido:
        raise Parada(
            f"a planilha oficial não confirma se {respostas.cidade} usa o emissor nacional",
            codigo="E0039",
        )
    pedido_v2.conferir(pedido, config, agora=agora, versao=LEIAUTE)
    relatorio.anotar(
        "Cidade, regime e serviço",
        "PASSOU",
        detalhe=f"{respostas.cidade}, serviço {respostas.c_trib_nac}, NBS {respostas.c_nbs}: {rota.motivo}",
    )

    def montar(numero: int, descricao: str) -> DpsInput:
        fatura = Invoice(
            payload={
                pedido_v2.CHAVE: conteudo(
                    respostas, cnpj=cnpj, competencia=agora.date(), descricao=descricao
                ).model_dump(mode="json")
            }
        )
        return entrada_da_dps(
            fatura,
            config,
            numero_dps=numero,
            prestador_cnpj=cnpj,
            settings=conf,
            agora=agora,
            versao_leiaute=LEIAUTE,
            d_compet=agora.date(),
            regime=regime,
        )

    def assinar(entrada: DpsInput) -> bytes:
        assinada = assinar_dps(dps_para_bytes(entrada), certificado)
        if problemas := pedido_v2.fora_do_xsd(assinada, LEIAUTE):
            raise Parada("; ".join(p["motivo"] for p in problemas), codigo="XSD")
        exigir_assinatura_valida(assinada, certificado)
        exigir_homologacao(assinada)
        return assinada

    feito = "assinada, aceita pelo XSD oficial e com a assinatura conferida"
    dps = assinar(montar(1, DESCRICAO))
    chave = chave_simulada(extrair_id(dps), LEIAUTE, ano_mes_da_dps(dps))
    relatorio.anotar(
        "Nota (DPS)", "PASSOU", leiaute=LEIAUTE.value, detalhe=f"{feito}; ambiente {AMBIENTE.value}"
    )
    (pasta / "dps.xml").write_bytes(dps)

    substituta = assinar(
        replace(montar(2, DESCRICAO_SUBSTITUTA), substituicao=Substituicao(chave, "99", MOTIVO))
    )
    chave_nova = chave_simulada(extrair_id(substituta), LEIAUTE, ano_mes_da_dps(substituta))
    relatorio.anotar(
        "Substituição",
        "PASSOU",
        codigo="cMotivo 99",
        leiaute=LEIAUTE.value,
        detalhe=f"{feito}; muda só a descrição, o que todos os regimes permitem",
    )
    (pasta / "dps-substituta.xml").write_bytes(substituta)

    evento = construir_pedido_evento(
        PedidoCancelamento(
            chave=chave_nova,
            cnpj_autor=cnpj,
            c_motivo="9",
            x_motivo=MOTIVO,
            ambiente=TP_AMB_HOMOLOGACAO,
            versao=LEIAUTE,
            dh_evento=agora,
        )
    )
    cancelamento = assinar_pedido_evento(evento, certificado)
    conferir_no_xsd(cancelamento, LEIAUTE)
    exigir_assinatura_valida(cancelamento, certificado)
    exigir_homologacao(cancelamento)
    relatorio.anotar(
        "Cancelamento",
        "PASSOU",
        codigo="e101101, cMotivo 9",
        leiaute=LEIAUTE.value,
        detalhe=f"pedido da substituta: {feito}",
    )
    (pasta / "cancelamento.xml").write_bytes(cancelamento)

    nota = nfse_da_dps(dps, chave, LEIAUTE)
    (pasta / "nota-de-teste.pdf").write_bytes(gerar_do_xml(nota.decode(), simulacao=True))
    relatorio.anotar(
        "PDF da nota", "PASSOU", detalhe="gerado neste computador, com a faixa SEM VALOR FISCAL"
    )
