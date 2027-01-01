"""O certificado da pessoa dona: do repositório do Windows ou de um arquivo .pfx, sempre só em memória."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.certificates import icp_brasil
from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.certificates.icp_brasil import ErroCadeia
from app.certificates.titular import titular_do_certificado
from app.core.config import Settings
from app.nfse.constants import FUSO_BR
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from cryptography.x509.oid import NameOID

from scripts.teste_restrita.conversa import Parada, dizer, escolher, perguntar, senha
from scripts.teste_restrita.repositorio_windows import (
    ChaveNaoExportavel,
    Repositorio,
    RepositorioDoUsuario,
    RepositorioIndisponivel,
)

DIAS_DE_AVISO = 30
TENTATIVAS_DE_SENHA = 3
#: Políticas de certificado de assinatura da ICP-Brasil (DOC-ICP-04): A1 em 2.16.76.1.2.1 e A3 em 2.16.76.1.2.3.
_POLITICAS = {"2.16.76.1.2.1.": "A1", "2.16.76.1.2.3.": "A3"}


@dataclass(frozen=True, slots=True)
class _Instalado:
    der: bytes
    rotulo: str


def obter(conf: Settings, abrir: Callable[[], Repositorio] = RepositorioDoUsuario) -> CertificadoA1:
    """Pergunta de onde vem o certificado e o devolve aberto."""
    origem = escolher(
        "De onde vem o certificado digital (e-CNPJ A1)?",
        ("Usar o certificado instalado neste Windows", "Usar um arquivo .pfx ou .p12"),
        padrao="1",
    )
    if origem == 0:
        instalado = _do_windows(conf, abrir)
        if instalado is not None:
            return instalado
        dizer("Use então o arquivo .pfx (a cópia de segurança do certificado) e a senha dele.")
    return _do_arquivo()


def _do_windows(conf: Settings, abrir: Callable[[], Repositorio]) -> CertificadoA1 | None:
    """O escolhido na lista, ou `None` (com a explicação na tela) quando o caminho é o arquivo."""
    try:
        repositorio = abrir()
        instalados = _utilizaveis(repositorio.listar(), conf)
    except RepositorioIndisponivel as exc:
        dizer(f"Não deu para ler os certificados do Windows: {exc}.")
        return None
    if not instalados:
        dizer(
            "Não há, no seu usuário do Windows, certificado ICP-Brasil com chave e dentro da validade."
        )
        return None
    numero = escolher(
        "Certificados ICP-Brasil do seu usuário:", [item.rotulo for item in instalados]
    )
    # A senha só existe entre o Windows e a leitura abaixo, na memória deste processo.
    de_uma_vez = secrets.token_urlsafe(32)
    try:
        return CertificadoA1.de_pfx(
            repositorio.exportar(instalados[numero].der, de_uma_vez), de_uma_vez
        )
    except ChaveNaoExportavel:
        dizer(
            "Este certificado foi instalado sem permitir a cópia da chave: o Windows não a entrega a outro programa. "
            "Nada foi alterado nele."
        )
    except (RepositorioIndisponivel, ErroCertificado):
        dizer("O Windows não entregou o certificado escolhido.")
    return None


def _utilizaveis(ders: list[bytes], conf: Settings) -> list[_Instalado]:
    """Só ICP-Brasil (a cadeia sobe até uma raiz oficial) e dentro da validade."""
    agora = datetime.now(UTC)
    achados = []
    for der in ders:
        try:
            folha = x509.load_der_x509_certificate(der)
            spki = folha.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
            icp_brasil.conferir_cadeia(
                folha,
                (),
                chave_publica_do_par=spki,
                confianca=icp_brasil.repositorio(conf),
                agora=agora,
            )
        except (ErroCadeia, ValueError):
            continue
        if agora < folha.not_valid_after_utc:
            achados.append(_Instalado(der, _rotulo(folha)))
    return achados


def _rotulo(folha: x509.Certificate) -> str:
    titular = titular_do_certificado(folha)
    assert titular is not None  # `conferir_cadeia` recusa o certificado sem titular
    nomes = folha.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    nome = nome_mascarado(str(nomes[0].value)) if nomes else "sem nome"
    return f"e-{titular.tipo} {_tipo(folha)}, {nome}, vence em {_dia(folha.not_valid_after_utc)}"


def _tipo(folha: x509.Certificate) -> str:
    try:
        politicas = folha.extensions.get_extension_for_class(x509.CertificatePolicies).value
    except x509.ExtensionNotFound:
        return "(tipo não informado)"
    for politica in politicas:
        for inicio, tipo in _POLITICAS.items():
            if politica.policy_identifier.dotted_string.startswith(inicio):
                return tipo
    return "(tipo não informado)"


def nome_mascarado(nome: str) -> str:
    """`PADARIA DO ZE LTDA:11222333000181` vira `P***** D* Z* L***`: dá para reconhecer, não para identificar."""
    palavras = nome.partition(":")[0].split()
    return " ".join(palavra[0] + "*" * (len(palavra) - 1) for palavra in palavras)


def _dia(quando: datetime) -> str:
    return quando.astimezone(FUSO_BR).strftime("%d/%m/%Y")


def _do_arquivo() -> CertificadoA1:
    def ler(resposta: str) -> bytes:
        caminho = Path(resposta.strip('"'))
        if not resposta or not caminho.is_file():
            raise ValueError("não achei esse arquivo; arraste o .pfx para esta janela")
        return caminho.read_bytes()

    pfx = perguntar("Caminho do arquivo .pfx", ler)
    for restantes in range(TENTATIVAS_DE_SENHA - 1, -1, -1):
        try:
            return CertificadoA1.de_pfx(pfx, senha("Senha do certificado"))
        except ErroCertificado:
            dizer(f"Senha incorreta ou arquivo que não é certificado. Tentativas: {restantes}.")
    raise Parada("o certificado não abriu: confira a senha e o arquivo", codigo="SENHA")


def conferir(certificado: CertificadoA1, conf: Settings) -> str:
    """Validade, tipo de chave, CNPJ e cadeia, sem rede. Devolve o resumo que pode ir para o relatório."""
    if certificado.expirado:
        raise Parada(
            f"o certificado venceu em {_dia(certificado.valido_ate)}: é preciso renovar antes de testar",
            codigo="CERTIFICADO_VENCIDO",
        )
    if not certificado.cnpj:
        raise Parada(
            "este certificado não é e-CNPJ: a NFS-e da empresa exige o e-CNPJ", codigo="SEM_CNPJ"
        )
    folha, extras, spki = certificado.para_conferencia()
    chave = folha.public_key()
    if not isinstance(chave, RSAPublicKey) or chave.key_size < 2048:
        raise Parada("a chave do certificado não é RSA de 2048 bits ou mais", codigo="CHAVE")
    try:
        cadeia = icp_brasil.conferir_cadeia(
            folha,
            extras,
            chave_publica_do_par=spki,
            confianca=icp_brasil.repositorio(conf),
            agora=datetime.now(UTC),
        )
    except ErroCadeia as exc:
        raise Parada(f"cadeia ICP-Brasil recusada: {exc}", codigo="CADEIA") from exc
    dias = certificado.dias_restantes
    resumo = (
        f"e-CNPJ {_tipo(folha)}, RSA {chave.key_size}, cadeia ICP-Brasil com {len(cadeia)} elos"
    )
    resumo += f", vence em {_dia(certificado.valido_ate)} ({dias} dias)"
    return resumo + (f". {aviso}" if (aviso := aviso_de_vencimento(certificado)) else "")


def aviso_de_vencimento(certificado: CertificadoA1) -> str:
    dias = certificado.dias_restantes
    if dias > DIAS_DE_AVISO:
        return ""
    return f"ATENÇÃO: faltam {dias} dia(s) para o certificado vencer; renove antes disso"
