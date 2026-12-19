"""`retEnviNFe` lido por `interpretar_autorizacao`, o leitor que a emissão e a contingência usam.

Casos portados de `tests/test_nfe_retorno.py`, `tests/test_nfe_autorizacao.py` e `tests/test_cofre_geradores_ramos.py`
quando apagamos `app/nfe/retorno.py` e `app/nfe/autorizacao.py`, que nada em `app/` chamava (decisão em
`docs/DECISOES.md`). Só entrou aqui o que o leitor em uso faz e ainda não tinha teste equivalente: lote processado sem
protocolo, denegação, rejeição com `nProt` e retorno vazio não autorizam nem montam `procNFe`. Respostas sintéticas.
"""

from __future__ import annotations

from app.nfe.servico import interpretar_autorizacao
from app.nfe.transporte import RespostaSefaz
from lxml import etree

NS = "http://www.portalfiscal.inf.br/nfe"
CHAVE = "1" * 44


def _resposta(cstat: str | None, protocolo: str = "") -> RespostaSefaz:
    cabeca = f"<cStat>{cstat}</cStat><xMotivo>motivo do lote</xMotivo>" if cstat else ""
    xml = f"<retEnviNFe xmlns='{NS}' versao='4.00'>{cabeca}{protocolo}</retEnviNFe>".encode()
    return RespostaSefaz(xml=xml, elemento=etree.fromstring(xml))


def _protocolo(cstat: str) -> str:
    numero = "<nProt>135260000000001</nProt>"
    return (
        f"<protNFe versao='4.00'><infProt><chNFe>{CHAVE}</chNFe><cStat>{cstat}</cStat>"
        f"<xMotivo>motivo da nota</xMotivo>{numero}</infProt></protNFe>"
    )


def _sem_autorizacao(resultado) -> None:
    assert resultado.protocolo is None
    assert resultado.procnfe is None


def test_lote_processado_sem_protocolo_nao_autoriza() -> None:
    """O erro clássico: ler o 104 do **lote** e concluir que a nota foi autorizada."""
    resultado = interpretar_autorizacao(_resposta("104"), b"<NFe/>", CHAVE)
    assert (resultado.cstat, resultado.motivo) == ("104", "motivo do lote")
    _sem_autorizacao(resultado)


def test_denegacao_e_desfecho_da_nota_e_nao_autoriza() -> None:
    """110: a nota existe e foi denegada; o cStat que sai é o da nota, não o do lote."""
    resultado = interpretar_autorizacao(_resposta("104", _protocolo("110")), b"<NFe/>", CHAVE)
    assert (resultado.cstat, resultado.motivo) == ("110", "motivo da nota")
    _sem_autorizacao(resultado)


def test_rejeicao_com_numero_de_protocolo_nao_prova_autorizacao() -> None:
    """Alguns autorizadores numeram também o protocolo da rejeição: o número sozinho não autoriza. (Sem `nProt`, o
    caso já está em `tests/test_nfe_protocolo_resposta.py`.)"""
    resultado = interpretar_autorizacao(_resposta("104", _protocolo("539")), b"<NFe/>", CHAVE)
    assert resultado.cstat == "539"
    _sem_autorizacao(resultado)


def test_retorno_sem_cstat_nem_protocolo_nunca_autoriza_por_omissao() -> None:
    resultado = interpretar_autorizacao(_resposta(None), b"<NFe/>", CHAVE)
    assert (resultado.cstat, resultado.recibo) == ("", None)
    _sem_autorizacao(resultado)
