"""Entrada do roteiro: `python -m scripts.teste_restrita` ensaia com o certificado da pessoa, sem enviar nada.

Com `--enviar`, depois do mesmo ensaio e da palavra de confirmação, faz o teste na Produção Restrita.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from app.certificates import conferencia
from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.certificates.revogacao import SituacaoRevogacao
from app.core.catalogo_erros import ErroDeCliente
from app.core.config import Settings
from app.db.session import obter_sessionmaker
from app.nfse.constants import FUSO_BR
from app.nfse.dps import ErroRegraDps
from app.nfse.servico import RegraDpsRecusada

from scripts.teste_restrita import certificado as certificados
from scripts.teste_restrita import motor_local
from scripts.teste_restrita import relatorio as relatorios
from scripts.teste_restrita.banco_local import BancoLocal
from scripts.teste_restrita.conversa import Parada, dizer, perguntar, sim_ou_nao
from scripts.teste_restrita.dados import REGIMES, Respostas, coletar
from scripts.teste_restrita.ensaio import ensaiar
from scripts.teste_restrita.envio import (
    Andamento,
    Envio,
    apagar_certificados,
    dps_assinada,
    preparar,
)
from scripts.teste_restrita.rede_fechada import RedeFechada, rede_fechada, sem_producao
from scripts.teste_restrita.relatorio import Relatorio
from scripts.teste_restrita.trava import execucao_unica

PALAVRA = "ENVIAR"
PRECISA_TER = """Antes de começar, tenha em mãos:
  - o e-CNPJ A1 da empresa: instalado neste Windows ou o arquivo .pfx com a senha;
  - a cidade e o regime da empresa (Simples, MEI ou não optante);
  - a inscrição municipal, se a prefeitura a cadastrou no sistema nacional;
  - o código de tributação nacional do serviço (6 dígitos);
  - o código NBS do serviço (9 dígitos; o roteiro ajuda a procurar);
  - o tipo da operação e a classificação do IBS/CBS (obrigatórios desde 01/10/2026; o contador sabe)."""


def configuracao_do_motor() -> Settings:
    """Sem `.env` nem variável do computador: ambiente de desenvolvimento, autorizador de mentira, nenhum host real."""
    with motor_local.sem_ambiente():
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


def _certificado(relatorio: Relatorio, conf: Settings) -> CertificadoA1:
    certificado = certificados.obter(conf)
    relatorio.esconder(
        certificado.cnpj,
        certificado.cpf,
        certificado.razao_social,
        (certificado.razao_social or "").partition(":")[0],
    )
    if aviso := certificados.aviso_de_vencimento(certificado):
        dizer(f"\n*** {aviso} ***\n")
    return certificado


def _esconder_respostas(relatorio: Relatorio, respostas: Respostas) -> None:
    relatorio.esconder(respostas.inscricao_municipal)
    if tomador := respostas.tomador:
        relatorio.esconder(
            tomador.documento, tomador.nome, tomador.logradouro, tomador.bairro, tomador.cep
        )


def _resumo(respostas: Respostas) -> str:
    return (
        f"{respostas.cidade}, {REGIMES[respostas.regime]}, serviço {respostas.c_trib_nac}, "
        f"R$ {respostas.valor.replace('.', ',')}"
    )


def ensaio(relatorio: Relatorio, pasta: Path) -> None:
    conf = configuracao_do_motor()
    with rede_fechada():
        certificado = _certificado(relatorio, conf)
        respostas = _respostas(relatorios.PASTA / "respostas.json", datetime.now(FUSO_BR))
        _esconder_respostas(relatorio, respostas)
        dizer(f"\nEnsaio: {_resumo(respostas)}. Nada será enviado.\n")
        ensaiar(respostas, certificado, conf, relatorio, pasta)
    relatorio.anotar(
        "Rede fechada",
        "PASSOU",
        detalhe="o programa não tentou abrir conexão, procurar endereço nem abrir outro programa",
    )


def envio(relatorio: Relatorio, pasta: Path) -> None:
    # Antes de ler o andamento: com duas janelas, a segunda emitiria outro par de notas por cima da primeira.
    with execucao_unica():
        _enviar(relatorio, pasta)


def _enviar(relatorio: Relatorio, pasta: Path) -> None:
    banco = BancoLocal()
    banco.conferir()
    conf = configuracao_do_motor()
    arquivo = relatorios.PASTA / "andamento.json"
    andamento = Andamento.ler(arquivo)
    antes = pasta / "conferencia-antes-do-envio"
    antes.mkdir()
    with rede_fechada():
        certificado = _certificado(relatorio, conf)
        if andamento is not None:
            respostas = andamento.as_respostas()
        else:
            respostas = _respostas(relatorios.PASTA / "respostas.json", datetime.now(FUSO_BR))
        _esconder_respostas(relatorio, respostas)
        ensaiar(respostas, certificado, conf, Relatorio("conferência", ""), antes)
    relatorio.anotar("Conferência antes do envio", "PASSOU", detalhe="o ensaio inteiro, sem rede")
    cnpj = str(certificado.cnpj)
    if andamento is None:
        hoje = datetime.now(FUSO_BR).date().isoformat()
        andamento = Andamento(arquivo, cnpj, hoje, respostas.como_dict())
    elif andamento.cnpj != cnpj:
        raise Parada("o teste em andamento é de outra empresa: use o mesmo e-CNPJ", codigo="CNPJ")
    else:
        dizer("\nHá um teste começado: ele continua de onde parou, sem repetir nota.")
    dizer(
        f"\nAmbiente: PRODUÇÃO RESTRITA (homologação, sem valor fiscal)\nNota: {_resumo(respostas)}\n"
        "O que será feito: emitir, consultar, baixar XML e PDF, substituir e cancelar."
    )
    if perguntar(f"Para enviar, digite {PALAVRA}", str) != PALAVRA:
        raise Parada(
            "sem a palavra de confirmação, nada foi enviado agora", codigo="NAO_CONFIRMADO"
        )
    _transmitir(banco, andamento, certificado, relatorio, pasta)


def _transmitir(
    banco: BancoLocal,
    andamento: Andamento,
    certificado: CertificadoA1,
    relatorio: Relatorio,
    pasta: Path,
) -> None:
    async def conversar(motor: Settings) -> None:
        pfx, senha = motor_local.pfx_em_memoria(certificado)
        async with motor_local.rotas() as cliente:
            sessoes = obter_sessionmaker()
            try:
                chave = await preparar(sessoes, andamento, pfx, senha)
                # A conferência que o cofre acabou de fazer; revogado, ela já teria parado o roteiro.
                conferido, _ = await conferencia.conferir(certificado, conf=motor)
                boa = conferido.revogacao is SituacaoRevogacao.BOA
                relatorio.anotar(
                    "Revogação do certificado",
                    "PASSOU" if boa else "NÃO CONFERIDA",
                    detalhe="fora das listas de revogados"
                    if boa
                    else f"a lista do emissor não respondeu ({conferido.motivo}); o teste continua",
                )
                consultar = motor_local.consulta_na_sefin(certificado, motor)
                await Envio(
                    cliente, chave, andamento, relatorio, pasta, consultar, dps_assinada(sessoes)
                ).executar()
            finally:
                await apagar_certificados(sessoes)

    terminou = False
    dizer("Preparando o banco do teste (na primeira vez, o Docker baixa o PostgreSQL)...")
    try:
        with motor_local.configurado(banco.ligar()) as motor, sem_producao():
            motor_local.criar_tabelas()
            asyncio.run(conversar(motor))
        # O andamento sai antes do banco: ao contrário, uma queda aqui deixaria um andamento sem banco.
        andamento.arquivo.unlink()
        terminou = True
    finally:
        banco.desligar(apagar=terminou)


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(
        prog="teste-restrita",
        description="Ensaio da NFS-e nacional 1.02 com o seu certificado, sem enviar nada.",
        allow_abbrev=False,
    )
    leitor.add_argument(
        "--enviar",
        action="store_true",
        help="depois do ensaio e da sua confirmação, envia à Produção Restrita (homologação)",
    )
    enviar = leitor.parse_args(argumentos).enviar
    if enviar:
        dizer("TESTE NA PRODUÇÃO RESTRITA: nada sai antes de você digitar a confirmação.\n")
    else:
        dizer("ENSAIO DA NFS-e NACIONAL 1.02: usa o seu certificado e NÃO envia nada a ninguém.\n")
    dizer(PRECISA_TER + "\n")
    modo = "envio à Produção Restrita" if enviar else "ensaio, sem envio"
    ressalva = "" if enviar else " (falta o que só o envio confere: revogação e cadastro)"
    relatorio = Relatorio(modo, relatorios.versao_do_motor(), ressalva)
    pasta = relatorios.nova_pasta("envio" if enviar else "ensaio")
    # A biblioteca de assinatura registra o XML em nível de depuração: o roteiro não escreve log nenhum.
    logging.disable(logging.CRITICAL)
    try:
        (envio if enviar else ensaio)(relatorio, pasta)
    except (KeyboardInterrupt, EOFError):
        detalhe = "interrompido pela pessoa"
        if enviar and (relatorios.PASTA / "andamento.json").exists():
            detalhe += (
                ". A nota de teste pode ter sido emitida: rode o mesmo comando, que pergunta ao sistema e continua sem "
                "repetir"
            )
        relatorio.anotar("Roteiro", "FALHOU", codigo="CANCELADO", detalhe=detalhe)
    except Exception as erro:
        codigo, explicacao = explicar(erro)
        relatorio.anotar("Parou aqui", "FALHOU", codigo=codigo, detalhe=explicacao)
    finally:
        logging.disable(logging.NOTSET)
    for etapa in relatorio.etapas:
        dizer(f"  {etapa.resultado:<14}{etapa.nome}: {etapa.codigo} {etapa.detalhe}".rstrip())
    destino = relatorio.gravar(pasta)
    fim = "" if enviar else " Nada foi enviado."
    dizer(f"\n{relatorio.resultado}.{fim} Relatório que pode ser mostrado: {destino}")
    dizer(
        "Os XMLs, o PDF e as respostas da mesma pasta têm dados da empresa: não publique nem mande a estranhos."
    )
    return 1 if relatorio.reprovado else 0


if __name__ == "__main__":
    sys.exit(main())
