"""Entrada do roteiro: `python -m scripts.teste_restrita` ensaia com o certificado da pessoa, sem enviar nada."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from app.certificates.cofre import ErroCertificado
from app.core.catalogo_erros import ErroDeCliente
from app.core.config import Settings
from app.nfse.constants import FUSO_BR
from app.nfse.dps import ErroRegraDps
from app.nfse.servico import RegraDpsRecusada

from scripts.teste_restrita import certificado as certificados
from scripts.teste_restrita import relatorio as relatorios
from scripts.teste_restrita.conversa import Parada, dizer, sim_ou_nao
from scripts.teste_restrita.dados import REGIMES, Respostas, coletar
from scripts.teste_restrita.ensaio import ensaiar
from scripts.teste_restrita.rede_fechada import RedeFechada, rede_fechada
from scripts.teste_restrita.relatorio import Relatorio

PRECISA_TER = """Antes de começar, tenha em mãos:
  - o e-CNPJ A1 da empresa: instalado neste Windows ou o arquivo .pfx com a senha;
  - a cidade e o regime da empresa (Simples, MEI ou não optante);
  - a inscrição municipal, se a prefeitura a cadastrou no sistema nacional;
  - o código de tributação nacional do serviço (6 dígitos);
  - o código NBS do serviço (9 dígitos; o roteiro ajuda a procurar);
  - o tipo da operação e a classificação do IBS/CBS (obrigatórios desde 01/10/2026; o contador sabe)."""


def configuracao_do_motor() -> Settings:
    """Sem ler `.env`: ambiente de desenvolvimento, autorizador de mentira e nenhum host real."""
    return Settings(_env_file=None, environment="development", nfse_adapter="mock")


def explicar(erro: Exception) -> tuple[str, str]:
    """Código e explicação de uma recusa local, sem o texto técnico do Python."""
    if isinstance(erro, ErroDeCliente):
        detalhes: Any = erro.extras.get("detalhes") or []
        codigos = ", ".join(sorted({d["regra"] for d in detalhes if d.get("regra")}))
        motivos = "; ".join(d["motivo"] for d in detalhes if d.get("motivo"))
        return codigos or str(erro.codigo), motivos or str(erro)
    if isinstance(erro, Parada):
        return erro.codigo, str(erro)
    if isinstance(erro, (ErroRegraDps, RegraDpsRecusada)):
        return erro.regra, str(erro)
    if isinstance(erro, RedeFechada):
        return "REDE", str(erro)
    if isinstance(erro, ErroCertificado):
        return "CERTIFICADO", str(erro)
    # O texto do erro desconhecido pode trazer dado da nota: só o tipo vai para a tela e o relatório.
    return type(
        erro
    ).__name__, "falha inesperada do roteiro; envie o relatório a quem cuida do sistema"


def _respostas(arquivo: Path, hoje: datetime) -> Respostas:
    guardadas = Respostas.ler(arquivo)
    if guardadas is not None:
        dizer(f"Da última vez: {guardadas.cidade}, serviço {guardadas.c_trib_nac}.")
        if sim_ou_nao("Usar as mesmas respostas?", padrao="S"):
            return guardadas
    respostas = coletar(hoje.date())
    respostas.gravar(arquivo)
    return respostas


def ensaio(relatorio: Relatorio, pasta: Path) -> None:
    conf = configuracao_do_motor()
    certificado = certificados.obter(conf)
    relatorio.esconder(
        certificado.cnpj,
        certificado.cpf,
        certificado.razao_social,
        (certificado.razao_social or "").partition(":")[0],
    )
    if aviso := certificados.aviso_de_vencimento(certificado):
        dizer(f"\n*** {aviso} ***\n")
    respostas = _respostas(relatorios.PASTA / "respostas.json", datetime.now(FUSO_BR))
    relatorio.esconder(respostas.inscricao_municipal)
    if tomador := respostas.tomador:
        relatorio.esconder(
            tomador.documento, tomador.nome, tomador.logradouro, tomador.bairro, tomador.cep
        )
    dizer(
        f"\nEnsaio: {respostas.cidade}, {REGIMES[respostas.regime]}, serviço {respostas.c_trib_nac}, "
        f"R$ {respostas.valor.replace('.', ',')}. Nada será enviado.\n"
    )
    ensaiar(respostas, certificado, conf, relatorio, pasta)


def main(argumentos: list[str] | None = None) -> int:
    argparse.ArgumentParser(
        prog="teste-restrita",
        description="Ensaio da NFS-e nacional 1.02 com o seu certificado, sem enviar nada.",
    ).parse_args(argumentos)
    dizer("ENSAIO DA NFS-e NACIONAL 1.02: usa o seu certificado e NÃO envia nada a ninguém.\n")
    dizer(PRECISA_TER + "\n")
    relatorio = Relatorio("ensaio, sem envio", relatorios.versao_do_motor())
    pasta = relatorios.nova_pasta("ensaio")
    # A biblioteca de assinatura registra o XML em nível de depuração: o roteiro não escreve log nenhum.
    logging.disable(logging.CRITICAL)
    try:
        with rede_fechada():
            ensaio(relatorio, pasta)
        relatorio.anotar("Rede fechada", "PASSOU", detalhe="nenhuma conexão foi tentada")
    except (KeyboardInterrupt, EOFError):
        relatorio.anotar(
            "Roteiro", "FALHOU", codigo="CANCELADO", detalhe="interrompido pela pessoa"
        )
    except Exception as erro:
        codigo, explicacao = explicar(erro)
        relatorio.anotar("Parou aqui", "FALHOU", codigo=codigo, detalhe=explicacao)
    finally:
        logging.disable(logging.NOTSET)
    for etapa in relatorio.etapas:
        dizer(f"  {etapa.resultado:<14}{etapa.nome}: {etapa.codigo} {etapa.detalhe}".rstrip())
    destino = relatorio.gravar(pasta)
    dizer(f"\n{relatorio.resultado}. Nada foi enviado. Relatório que pode ser mostrado: {destino}")
    dizer(
        "Os XMLs, o PDF e as respostas da mesma pasta têm dados da empresa: não publique nem mande a estranhos."
    )
    return 0 if relatorio.resultado == "APROVADO" else 1


if __name__ == "__main__":
    sys.exit(main())
