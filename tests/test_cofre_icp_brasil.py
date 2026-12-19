"""Conferência do A1 contra a ICP-Brasil: repositório, cadeia, revogação e política no envio e no uso (ADR 0040).

Tudo com AC sintética e transporte falso: nenhum teste lê certificado real nem fala com a rede externa. O pacote
oficial das ACs (`ACcompactado.zip`) é lido do repositório, com o SHA-512 conferido, só para provar que as raízes
oficiais carregam.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from app.certificates import conferencia, icp_brasil, revogacao
from app.certificates import service as certificados
from app.certificates.cofre import CertificadoA1, selar_pfx
from app.certificates.icp_brasil import ErroCadeia, ErroRepositorioICP
from app.certificates.revogacao import Pedido, SituacaoRevogacao
from app.certificates.titular import OID_CNPJ, OID_DADOS_PF, Titular, titular_do_certificado
from app.core.config import Settings
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.tenant import TenantCertificate
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    PublicFormat,
    pkcs12,
)
from cryptography.x509.oid import ExtendedKeyUsageOID, ObjectIdentifier
from sqlalchemy import select

from tests.icp_sintetica import (
    CPF,
    NASCIMENTO,
    NIS,
    PADRAO,
    RG,
    IcpSintetica,
    campo_pf,
    certificado_de_ac,
    chave_rsa,
    der_texto,
    nome,
    pontos_de_lcr,
    uso_de_ac,
    uso_de_titular,
)
from tests.test_fase2_certificado import SENHA

URL_LCR = "http://lcr.ac-sintetica.example/ac.crl"
URL_LCR_2 = "http://lcr2.ac-sintetica.example/ac.crl"
URL_LCR_RAIZ = "http://lcr.ac-sintetica.example/raiz.crl"
#: O instante da rodada: os certificados sintéticos têm a validade contada dele, e uma data fixa vence.
AGORA = datetime.now(UTC)


def _conf(**campos: object) -> Settings:
    return Settings(environment="test", **campos)  # type: ignore[arg-type]


def _pfx(certificado: x509.Certificate, chave, cas=(PADRAO.ac,)) -> bytes:
    return pkcs12.serialize_key_and_certificates(
        name=b"a1",
        key=chave,
        cert=certificado,
        cas=list(cas) or None,
        encryption_algorithm=BestAvailableEncryption(SENHA),
    )


def _a1(certificado: x509.Certificate, chave, cas=(PADRAO.ac,)) -> CertificadoA1:
    return CertificadoA1.de_pfx(_pfx(certificado, chave, cas), SENHA)


def _der(lcr: x509.CertificateRevocationList) -> bytes:
    return lcr.public_bytes(Encoding.DER)


def _ac_com_lcr() -> x509.Certificate:
    """A mesma AC sintética (nome e chave), agora com o endereço da LCR da raiz: a cadeia inteira tem como ser
    conferida, e a revogação pode sair `BOA`."""
    return certificado_de_ac(
        sujeito=PADRAO.nome_ac,
        chave=PADRAO.chave_ac,
        emissor=PADRAO.nome_raiz,
        chave_emissor=PADRAO.chave_raiz,
        basicas=x509.BasicConstraints(ca=True, path_length=0),
        uso=uso_de_ac(),
        lcr=(URL_LCR_RAIZ,),
    )


def _titular_de_ac_curta() -> tuple[x509.Certificate, rsa.RSAPrivateKey, x509.Certificate]:
    """Titular emitido por uma AC que vence antes da raiz: o fim da cadeia é o dela."""
    chave_ac, chave = chave_rsa(), chave_rsa()
    ac = certificado_de_ac(
        sujeito=nome("AC Curta"),
        chave=chave_ac,
        emissor=PADRAO.nome_raiz,
        chave_emissor=PADRAO.chave_raiz,
        fim=AGORA + timedelta(days=30),
        basicas=x509.BasicConstraints(ca=True, path_length=0),
        uso=uso_de_ac(),
    )
    return PADRAO.titular(chave, emissor=nome("AC Curta"), chave_emissor=chave_ac), chave, ac


def _lcrs_boas(transporte: TransporteFalso) -> x509.Certificate:
    """LCR da AC e da raiz sem revogação; devolve a AC com endereço de LCR para ir no PFX."""
    transporte.respostas[URL_LCR] = _der(PADRAO.lcr())
    transporte.respostas[URL_LCR_RAIZ] = _der(
        PADRAO.lcr(emissor=PADRAO.nome_raiz, chave=PADRAO.chave_raiz)
    )
    return _ac_com_lcr()


class TransporteFalso:
    """Responde por URL; conta as chamadas para provar o cache."""

    def __init__(self, respostas: dict[str, bytes | Exception]) -> None:
        self.respostas = respostas
        self.chamadas: list[str] = []

    async def __call__(self, pedido: Pedido) -> bytes:
        self.chamadas.append(pedido.url)
        resposta = self.respostas[pedido.url]
        if isinstance(resposta, Exception):
            raise resposta
        return resposta


@pytest.fixture
def transporte(monkeypatch) -> TransporteFalso:
    falso = TransporteFalso({})
    monkeypatch.setattr(revogacao, "transporte", falso)
    return falso


# ---------------------------------------------------------------------------
# Repositório de confiança
# ---------------------------------------------------------------------------


class TestRepositorio:
    def test_pacote_oficial_carrega_as_raizes_icp_brasil_com_hash_conferido(self) -> None:
        confianca = icp_brasil.repositorio(_conf(certificado_raizes_sinteticas_pem=""))
        nomes = {r.subject.rfc4514_string() for r in confianca.raizes}
        assert any("Autoridade Certificadora Raiz Brasileira v5" in n for n in nomes)
        assert any("Autoridade Certificadora Raiz Brasileira v10" in n for n in nomes)
        assert len(confianca.intermediarias) > 100
        assert confianca.raizes_sinteticas == ()

    def test_raiz_sintetica_so_por_configuracao_e_marcada(self) -> None:
        confianca = icp_brasil.repositorio(_conf(certificado_raizes_sinteticas_pem=PADRAO.raiz_pem))
        assert PADRAO.raiz in confianca.raizes
        assert confianca.raizes_sinteticas == (PADRAO.raiz,)

    def test_raiz_sintetica_e_recusada_em_producao(self) -> None:
        with pytest.raises(ErroRepositorioICP, match="production"):
            icp_brasil.repositorio(
                Settings(
                    environment="production", certificado_raizes_sinteticas_pem=PADRAO.raiz_pem
                )
            )

    def test_pacote_com_hash_divergente_nao_vira_ancora(self) -> None:
        with pytest.raises(ErroRepositorioICP, match="SHA-512"):
            icp_brasil.repositorio(_conf(certificado_icp_pacote_sha512="0" * 128))

    def test_hash_vazio_tambem_recusa(self) -> None:
        with pytest.raises(ErroRepositorioICP, match="SHA-512"):
            icp_brasil.repositorio(_conf(certificado_icp_pacote_sha512=""))

    def test_pacote_ausente(self, tmp_path: Path) -> None:
        with pytest.raises(ErroRepositorioICP, match="não encontrado"):
            icp_brasil.repositorio(_conf(certificado_icp_pacote=str(tmp_path / "nao-existe.zip")))

    def _pacote(self, tmp_path: Path, *certificados: bytes) -> tuple[str, str]:
        caminho = tmp_path / "pacote.zip"
        with zipfile.ZipFile(caminho, "w") as pacote:
            for posicao, bruto in enumerate(certificados):
                pacote.writestr(f"c{posicao}.crt", bruto)
        return str(caminho), hashlib.sha512(caminho.read_bytes()).hexdigest()

    def test_pacote_proprio_em_der_com_caminho_absoluto(self, tmp_path: Path) -> None:
        icp = IcpSintetica("DER")
        caminho, sha = self._pacote(
            tmp_path, icp.raiz.public_bytes(Encoding.DER), icp.ac.public_bytes(Encoding.DER)
        )
        confianca = icp_brasil.repositorio(
            _conf(
                certificado_icp_pacote=caminho,
                certificado_icp_pacote_sha512=sha.upper(),
                certificado_raizes_sinteticas_pem="",
            )
        )
        assert confianca.raizes == (icp.raiz,)
        assert confianca.intermediarias == (icp.ac,)

    def test_le_o_zip_dos_mesmos_bytes_cujo_hash_conferiu(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Hash numa leitura e ZIP em outra deixava o arquivo ser trocado entre as duas (o disco muda aqui)."""
        conferida, trocada = IcpSintetica("Conferida"), IcpSintetica("Trocada")
        caminho, _ = self._pacote(tmp_path, trocada.raiz.public_bytes(Encoding.DER))
        bom = tmp_path / "bom"
        bom.mkdir()
        _, sha_bom = self._pacote(bom, conferida.raiz.public_bytes(Encoding.DER))
        bytes_bons = (bom / "pacote.zip").read_bytes()
        original = Path.read_bytes
        monkeypatch.setattr(
            Path, "read_bytes", lambda eu: bytes_bons if eu == Path(caminho) else original(eu)
        )
        confianca = icp_brasil.repositorio(
            _conf(
                certificado_icp_pacote=caminho,
                certificado_icp_pacote_sha512=sha_bom,
                certificado_raizes_sinteticas_pem="",
            )
        )
        assert confianca.raizes == (conferida.raiz,)

    def test_caminho_relativo_parte_do_projeto_e_nao_da_pasta_do_processo(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """O worker pode subir de outra pasta: o pacote oficial continua sendo o do projeto."""
        monkeypatch.chdir(tmp_path)
        icp_brasil._montar.cache_clear()
        assert len(icp_brasil.repositorio(_conf()).intermediarias) > 100

    def test_pacote_sem_raiz_utilizavel(self, tmp_path: Path) -> None:
        caminho, sha = self._pacote(tmp_path, PADRAO.ac.public_bytes(Encoding.DER))
        with pytest.raises(ErroRepositorioICP, match="nenhuma raiz"):
            icp_brasil.repositorio(
                _conf(
                    certificado_icp_pacote=caminho,
                    certificado_icp_pacote_sha512=sha,
                    certificado_raizes_sinteticas_pem="",
                )
            )


# ---------------------------------------------------------------------------
# Cadeia, titular e ACs
# ---------------------------------------------------------------------------


def _conferir(
    certificado: x509.Certificate,
    chave,
    *,
    extras: tuple[x509.Certificate, ...] = (PADRAO.ac,),
    confianca: icp_brasil.RepositorioDeConfianca | None = None,
    agora: datetime | None = None,
) -> tuple[x509.Certificate, ...]:
    a1 = _a1(certificado, chave, extras)
    folha, cadeia_pfx, spki = a1.para_conferencia()
    return icp_brasil.conferir_cadeia(
        folha,
        cadeia_pfx,
        chave_publica_do_par=spki,
        confianca=confianca or icp_brasil.repositorio(_conf()),
        agora=agora or datetime.now(UTC),
    )


def _repositorio_com(*certificados: x509.Certificate) -> icp_brasil.RepositorioDeConfianca:
    pem = "".join(c.public_bytes(Encoding.PEM).decode() for c in certificados)
    return icp_brasil.repositorio(_conf(certificado_raizes_sinteticas_pem=pem))


class TestCadeia:
    def test_a1_da_ac_sintetica_sobe_ate_a_raiz(self) -> None:
        chave = chave_rsa()
        cadeia = _conferir(PADRAO.titular(chave), chave)
        assert cadeia == (cadeia[0], PADRAO.ac, PADRAO.raiz)

    def test_sem_cadeia_no_pfx_usa_a_ac_do_repositorio(self) -> None:
        chave = chave_rsa()
        confianca = _repositorio_com(PADRAO.raiz, PADRAO.ac)
        cadeia = _conferir(PADRAO.titular(chave), chave, extras=(), confianca=confianca)
        assert cadeia[1:] == (PADRAO.ac, PADRAO.raiz)

    def test_titular_emitido_direto_pela_raiz(self) -> None:
        chave = chave_rsa()
        certificado = PADRAO.titular(
            chave, emissor=PADRAO.nome_raiz, chave_emissor=PADRAO.chave_raiz
        )
        assert _conferir(certificado, chave, extras=())[-1] == PADRAO.raiz

    def test_autoassinado_e_recusado(self) -> None:
        chave = chave_rsa()
        certificado = PADRAO.titular(
            chave, emissor=nome("Empresa Teste LTDA:x"), chave_emissor=chave
        )
        with pytest.raises(ErroCadeia, match="não sobe até uma raiz") as erro:
            _conferir(certificado, chave, extras=())
        assert erro.value.codigo == "CERTIFICADO_CADEIA_INVALIDA"

    def test_raiz_trazida_no_pfx_nao_e_ancora(self) -> None:
        intrusa = IcpSintetica("Intrusa")
        chave = chave_rsa()
        with pytest.raises(ErroCadeia, match="não sobe até uma raiz"):
            _conferir(intrusa.titular(chave), chave, extras=(intrusa.ac, intrusa.raiz))

    def test_chave_privada_de_outro_certificado(self) -> None:
        """O `cryptography` não serializa PKCS#12 com par trocado, mas outro gerador serializa: a conferência
        compara o certificado com a chave pública **derivada da chave privada**, venha de onde vier."""
        chave, outra = chave_rsa(), chave_rsa()
        spki_da_outra = outra.public_key().public_bytes(
            Encoding.DER, PublicFormat.SubjectPublicKeyInfo
        )
        with pytest.raises(ErroCadeia, match="não corresponde"):
            icp_brasil.conferir_cadeia(
                PADRAO.titular(chave),
                (PADRAO.ac,),
                chave_publica_do_par=spki_da_outra,
                confianca=icp_brasil.repositorio(_conf()),
                agora=datetime.now(UTC),
            )

    def test_cadeia_longa_demais(self) -> None:
        nomes = [nome(f"AC Nivel {n}") for n in range(icp_brasil.PROFUNDIDADE_MAXIMA + 1)]
        chaves = [chave_rsa() for _ in nomes]
        acs = [
            certificado_de_ac(
                sujeito=nomes[n],
                chave=chaves[n],
                emissor=nomes[n - 1] if n else PADRAO.nome_ac,
                chave_emissor=chaves[n - 1] if n else PADRAO.chave_ac,
                basicas=x509.BasicConstraints(ca=True, path_length=None),
                uso=uso_de_ac(),
            )
            for n in range(len(nomes))
        ]
        chave = chave_rsa()
        certificado = PADRAO.titular(chave, emissor=nomes[-1], chave_emissor=chaves[-1])
        with pytest.raises(ErroCadeia, match="mais longa"):
            _conferir(certificado, chave, extras=(PADRAO.ac, *acs))


class TestTitular:
    @pytest.mark.parametrize(
        ("campos", "trecho"),
        [
            (
                {"basicas": x509.BasicConstraints(ca=True, path_length=None)},
                "autoridade certificadora",
            ),
            ({"sem_uso": True}, "não declara o uso"),
            ({"uso": uso_de_titular(assinatura=False)}, "assinatura digital"),
            ({"estendido": (ExtendedKeyUsageOID.EMAIL_PROTECTION,)}, "autenticação de cliente"),
            ({"apenas_cn": True}, "2.16.76.1.3.3"),
            ({"cnpj": "11222333000180"}, "2.16.76.1.3.3"),
            ({"san_valor": b"\x30\x0e" + b"11222333000181"}, "2.16.76.1.3.3"),
            # Tamanho em forma longa: o texto não é um CNPJ de 14 posições.
            ({"san_valor": b"\x0c\x81\x80" + b"1" * 128}, "2.16.76.1.3.3"),
        ],
    )
    def test_titular_fora_do_perfil_e_recusado(self, campos: dict, trecho: str) -> None:
        chave = chave_rsa()
        with pytest.raises(ErroCadeia, match=trecho):
            _conferir(PADRAO.titular(chave, **campos), chave)

    def test_san_de_outro_oid_nao_conta_como_cnpj(self) -> None:
        chave = chave_rsa()
        certificado = PADRAO.titular(chave, apenas_cn=True)
        # Só o OID do CPF (2.16.76.1.3.1) no SAN: o CNPJ continua faltando.
        san = x509.SubjectAlternativeName(
            [x509.OtherName(ObjectIdentifier("2.16.76.1.3.1"), der_texto("0" * 20))]
        )
        assert titular_do_certificado(certificado) is None
        construido = (
            x509.CertificateBuilder()
            .subject_name(certificado.subject)
            .issuer_name(certificado.issuer)
            .public_key(certificado.public_key())
            .serial_number(1)
            .not_valid_before(certificado.not_valid_before_utc)
            .not_valid_after(certificado.not_valid_after_utc)
            .add_extension(san, critical=False)
            .sign(PADRAO.chave_ac, certificado.signature_hash_algorithm)  # type: ignore[arg-type]
        )
        assert titular_do_certificado(construido) is None

    @pytest.mark.parametrize("tag", [0x04, 0x13, 0x16])
    def test_cnpj_em_outras_tags_de_texto_e_alfanumerico(self, tag: int) -> None:
        chave = chave_rsa()
        certificado = PADRAO.titular(chave, san_valor=der_texto("12ABC34501DE35", tag))
        assert titular_do_certificado(certificado) == Titular("CNPJ", "12ABC34501DE35")

    def test_cnpj_alfanumerico_do_titular_chega_ao_a1(self) -> None:
        """O CNPJ do A1 é o do titular conferido, com letras; antes saía do leitor que só aceita dígitos."""
        chave = chave_rsa()
        # Só no SAN: o CN não traz o CNPJ, então nenhuma leitura de reserva acha outro valor.
        certificado = PADRAO.titular(chave, cnpj=None, san_valor=der_texto("12ABC34501DE35"))
        a1 = _a1(certificado, chave)
        assert (a1.cnpj, a1.cpf) == ("12ABC34501DE35", None)
        assert _conferir(certificado, chave)[-1] == PADRAO.raiz

    def test_sem_restricoes_basicas_e_sem_uso_estendido_passam(self) -> None:
        chave = chave_rsa()
        certificado = (
            x509.CertificateBuilder()
            .subject_name(nome("Empresa Teste LTDA:11222333000181"))
            .issuer_name(PADRAO.nome_ac)
            .public_key(chave.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(days=1))
            .not_valid_after(datetime.now(UTC) + timedelta(days=30))
            .add_extension(uso_de_titular(), critical=True)
            .add_extension(
                x509.SubjectAlternativeName(
                    [x509.OtherName(OID_CNPJ, der_texto("11222333000181"))]
                ),
                critical=False,
            )
            .sign(PADRAO.chave_ac, PADRAO.raiz.signature_hash_algorithm)  # type: ignore[arg-type]
        )
        assert _conferir(certificado, chave)[-1] == PADRAO.raiz

    def test_titular_ainda_nao_valido(self) -> None:
        chave = chave_rsa()
        certificado = PADRAO.titular(chave, inicio=datetime.now(UTC) + timedelta(days=2))
        with pytest.raises(ErroCadeia, match="ainda não é válido"):
            _conferir(certificado, chave)

    def test_validade_vale_no_primeiro_instante_e_a_da_ac_acaba_no_ultimo(self) -> None:
        """RFC 5280: `notBefore` entra; para a AC, o instante do vencimento já é recusado."""
        certificado, chave, ac = _titular_de_ac_curta()
        assert _conferir(certificado, chave, extras=(ac,), agora=certificado.not_valid_before_utc)
        fim = ac.not_valid_after_utc
        assert _conferir(certificado, chave, extras=(ac,), agora=fim - timedelta(seconds=1))
        with pytest.raises(ErroCadeia, match="está vencida"):
            _conferir(certificado, chave, extras=(ac,), agora=fim)

    def test_titular_vencido_passa_na_cadeia(self) -> None:
        """Vencido segue a regra de sempre: entra sinalizado e é recusado no uso, com código próprio."""
        chave = chave_rsa()
        certificado = PADRAO.titular(
            chave, inicio=datetime.now(UTC) - timedelta(days=10), dias_validade=-1
        )
        assert _conferir(certificado, chave)[-1] == PADRAO.raiz


class TestTitularPessoaFisica:
    """e-CPF (DOC-ICP-04, `sources/oficiais/iti-doc-icp-04-2026-12-15/`): só o CPF sai do campo 2.16.76.1.3.1."""

    def _e_cpf(self, chave, **campos) -> x509.Certificate:
        padrao = {"cnpj": None, "san_valor": campo_pf(), "san_oid": OID_DADOS_PF}
        padrao.update(campos)
        return PADRAO.titular(chave, **padrao)

    def test_e_cpf_e_aceito_com_o_titular_por_cpf(self) -> None:
        chave = chave_rsa()
        certificado = self._e_cpf(chave)
        assert _conferir(certificado, chave)[-1] == PADRAO.raiz
        a1 = _a1(certificado, chave)
        assert (a1.cpf, a1.cnpj, a1.titular) == (CPF, None, Titular("CPF", CPF))

    def test_nascimento_nis_e_rg_nao_ficam_no_objeto(self) -> None:
        chave = chave_rsa()
        a1 = _a1(self._e_cpf(chave), chave)
        visivel = repr(a1) + repr(a1.saude()) + repr(a1.titular)
        for dado in (NASCIMENTO, NIS, RG):
            assert dado not in visivel

    def test_cpf_com_dv_errado_nao_identifica(self) -> None:
        chave = chave_rsa()
        certificado = self._e_cpf(chave, san_valor=campo_pf("52998224724"))
        assert titular_do_certificado(certificado) is None
        with pytest.raises(ErroCadeia, match="nem por CPF"):
            _conferir(certificado, chave)

    def test_campo_pf_malformado_e_ignorado(self) -> None:
        certificado = self._e_cpf(chave_rsa(), san_valor=b"\x30\x03abc")
        assert titular_do_certificado(certificado) is None

    @pytest.mark.parametrize(
        ("numero", "esperado"),
        [
            (CPF, Titular("CPF", CPF)),
            ("11222333000181", Titular("CNPJ", "11222333000181")),
            ("123", None),
        ],
    )
    def test_depois_de_2028_o_titular_vem_do_serial_number(self, numero: str, esperado) -> None:
        """Os `otherName` ficam opcionais após 31/12/2028; o DN do titular traz `serialNumber = <CPF|CNPJ>`."""
        certificado = PADRAO.titular(chave_rsa(), cnpj=None, serial_dn=numero)
        assert titular_do_certificado(certificado) == esperado


class TestAcs:
    def _ac(self, **campos) -> tuple[x509.Certificate, object]:
        chave = chave_rsa()
        padrao = {
            "sujeito": nome("AC Quebrada"),
            "chave": chave,
            "emissor": PADRAO.nome_raiz,
            "chave_emissor": PADRAO.chave_raiz,
            "basicas": x509.BasicConstraints(ca=True, path_length=0),
            "uso": uso_de_ac(),
        }
        padrao.update(campos)
        return certificado_de_ac(**padrao), chave

    def _titular_de(self, ac: x509.Certificate, chave_ac) -> tuple[x509.Certificate, object]:
        chave = chave_rsa()
        return PADRAO.titular(chave, emissor=ac.subject, chave_emissor=chave_ac), chave

    @pytest.mark.parametrize(
        ("campos", "trecho"),
        [
            ({"basicas": None}, "não se declara AC"),
            ({"basicas": x509.BasicConstraints(ca=False, path_length=None)}, "não é AC"),
            ({"uso": uso_de_titular()}, "assinar certificado"),
            ({"fim": datetime.now(UTC) - timedelta(days=1)}, "vencida"),
            ({"inicio": datetime.now(UTC) + timedelta(days=1)}, "ainda não é válido"),
        ],
    )
    def test_ac_fora_do_perfil_e_recusada(self, campos: dict, trecho: str) -> None:
        ac, chave_ac = self._ac(**campos)
        certificado, chave = self._titular_de(ac, chave_ac)
        with pytest.raises(ErroCadeia, match=trecho):
            _conferir(certificado, chave, extras=(ac,))

    def test_ac_sem_uso_declarado_passa(self) -> None:
        ac, chave_ac = self._ac(uso=None)
        certificado, chave = self._titular_de(ac, chave_ac)
        assert _conferir(certificado, chave, extras=(ac,))[1] == ac

    def test_profundidade_alem_do_permitido_pela_raiz(self) -> None:
        """A raiz sintética admite uma AC abaixo dela (`path_length=1`); duas passam do limite."""
        de_baixo, chave_baixo = self._ac(
            sujeito=nome("AC Segundo Nivel"),
            emissor=PADRAO.nome_ac,
            chave_emissor=PADRAO.chave_ac,
            basicas=x509.BasicConstraints(ca=True, path_length=None),
        )
        certificado, chave = self._titular_de(de_baixo, chave_baixo)
        with pytest.raises(ErroCadeia, match="nesta profundidade"):
            _conferir(certificado, chave, extras=(PADRAO.ac, de_baixo))


# ---------------------------------------------------------------------------
# Revogação por LCR
# ---------------------------------------------------------------------------


class TestRevogacao:
    def _titular(self, *, lcr=(URL_LCR,), serial: int | None = None) -> x509.Certificate:
        return PADRAO.titular(chave_rsa(), lcr=lcr, serial=serial)

    async def test_sem_endereco_de_lcr_e_indeterminada(self, transporte) -> None:
        resultado = await revogacao.consultar(
            PADRAO.titular(chave_rsa()), PADRAO.ac, conf=_conf(), agora=AGORA
        )
        assert resultado.situacao is SituacaoRevogacao.INDETERMINADA
        assert resultado.motivo == "sem_endereco_de_lcr"
        assert transporte.chamadas == []

    async def test_ldap_nao_e_endereco_consultado(self) -> None:
        certificado = self._titular(lcr=("ldap://diretorio/ac", URL_LCR))
        assert revogacao.enderecos_de_lcr(certificado) == [URL_LCR]

    async def test_fora_da_lcr_e_boa_e_fica_em_cache(self, transporte) -> None:
        agora = datetime.now(UTC)
        transporte.respostas[URL_LCR] = _der(PADRAO.lcr([123]))
        certificado = self._titular()
        primeiro = await revogacao.consultar(certificado, PADRAO.ac, conf=_conf(), agora=agora)
        segundo = await revogacao.consultar(certificado, PADRAO.ac, conf=_conf(), agora=agora)
        assert primeiro.situacao is segundo.situacao is SituacaoRevogacao.BOA
        assert transporte.chamadas == [URL_LCR]

    async def test_cache_respeita_o_teto_configurado(self, transporte) -> None:
        agora = datetime.now(UTC)
        transporte.respostas[URL_LCR] = _der(PADRAO.lcr())
        certificado = self._titular()
        conf = _conf(certificado_revogacao_cache_max_s=60)
        resultado = await revogacao.consultar(certificado, PADRAO.ac, conf=conf, agora=agora)
        assert resultado.valido_ate == agora + timedelta(seconds=60)
        await revogacao.consultar(
            certificado, PADRAO.ac, conf=conf, agora=agora + timedelta(seconds=61)
        )
        assert transporte.chamadas == [URL_LCR, URL_LCR]

    async def test_serial_na_lcr_e_revogada(self, transporte) -> None:
        certificado = self._titular(serial=4242)
        transporte.respostas[URL_LCR] = PADRAO.lcr([4242]).public_bytes(Encoding.PEM)
        resultado = await revogacao.consultar(
            certificado, PADRAO.ac, conf=_conf(), agora=datetime.now(UTC)
        )
        assert resultado.situacao is SituacaoRevogacao.REVOGADA
        assert resultado.motivo == "consta_na_lcr"

    @pytest.mark.parametrize(
        ("lcr", "motivo"),
        [
            (lambda: b"isto nao e LCR", "lcr_ilegivel"),
            (
                lambda: _der(PADRAO.lcr(emissor=PADRAO.nome_raiz, chave=PADRAO.chave_raiz)),
                "lcr_de_outro_emissor",
            ),
            (lambda: _der(PADRAO.lcr(chave=PADRAO.chave_raiz)), "lcr_assinatura_invalida"),
            (
                lambda: _der(
                    PADRAO.lcr(
                        ultima=datetime.now(UTC) - timedelta(days=3),
                        proxima=datetime.now(UTC) - timedelta(days=1),
                    )
                ),
                "lcr_desatualizada",
            ),
            (
                lambda: _der(PADRAO.lcr(ultima=datetime.now(UTC) + timedelta(hours=1))),
                "lcr_do_futuro",
            ),
            (lambda: httpx.ConnectTimeout("lento"), "indisponivel"),
            (lambda: revogacao.ErroDeConsulta("lcr_grande_demais"), "lcr_grande_demais"),
        ],
    )
    async def test_lcr_que_nao_serve_e_indeterminada(self, transporte, lcr, motivo: str) -> None:
        transporte.respostas[URL_LCR] = lcr()
        resultado = await revogacao.consultar(
            self._titular(), PADRAO.ac, conf=_conf(), agora=datetime.now(UTC)
        )
        assert resultado.situacao is SituacaoRevogacao.INDETERMINADA
        assert resultado.motivo == motivo

    async def test_falha_fica_em_cache_curto(self, transporte) -> None:
        agora = datetime.now(UTC)
        transporte.respostas[URL_LCR] = httpx.ConnectError("fora")
        certificado = self._titular()
        conf = _conf(certificado_revogacao_cache_falha_s=30)
        for _ in range(2):
            resultado = await revogacao.consultar(certificado, PADRAO.ac, conf=conf, agora=agora)
            assert resultado.motivo == "indisponivel"
        assert transporte.chamadas == [URL_LCR]
        transporte.respostas[URL_LCR] = _der(PADRAO.lcr())
        depois = await revogacao.consultar(
            certificado, PADRAO.ac, conf=conf, agora=agora + timedelta(seconds=31)
        )
        assert depois.situacao is SituacaoRevogacao.BOA

    async def test_segundo_endereco_cobre_o_primeiro(self, transporte) -> None:
        transporte.respostas[URL_LCR] = httpx.ConnectError("fora")
        transporte.respostas[URL_LCR_2] = _der(PADRAO.lcr())
        resultado = await revogacao.consultar(
            self._titular(lcr=(URL_LCR, URL_LCR_2)),
            PADRAO.ac,
            conf=_conf(),
            agora=datetime.now(UTC),
        )
        assert resultado.situacao is SituacaoRevogacao.BOA
        assert transporte.chamadas == [URL_LCR, URL_LCR_2]

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/ac.crl",
            "http://169.254.169.254/latest/meta-data",
            "http://localhost/ac.crl",
            "http://[::1]/ac.crl",
            "http://10.0.0.8/ac.crl",
        ],
    )
    async def test_endereco_interno_e_recusado_antes_da_conexao(self, transporte, url: str) -> None:
        resultado = await revogacao.consultar(
            self._titular(lcr=(url,)), PADRAO.ac, conf=_conf(), agora=datetime.now(UTC)
        )
        assert resultado.situacao is SituacaoRevogacao.INDETERMINADA
        assert resultado.motivo == "endereco_recusado"
        assert transporte.chamadas == []

    async def test_nome_que_resolve_para_endereco_interno_e_recusado(
        self, transporte, monkeypatch
    ) -> None:
        from app.webhooks import service as webhooks

        async def _interno(host: str) -> list[str]:
            return ["127.0.0.1"]

        monkeypatch.setattr(webhooks, "resolver_nome", _interno)
        resultado = await revogacao.consultar(
            self._titular(), PADRAO.ac, conf=_conf(), agora=datetime.now(UTC)
        )
        assert resultado.motivo == "endereco_recusado"
        assert transporte.chamadas == []

    async def test_cadeia_revoga_pela_ac_e_combina_prazos(self, transporte) -> None:
        agora = datetime.now(UTC)
        ac = certificado_de_ac(
            sujeito=PADRAO.nome_ac,
            chave=PADRAO.chave_ac,
            emissor=PADRAO.nome_raiz,
            chave_emissor=PADRAO.chave_raiz,
            basicas=x509.BasicConstraints(ca=True, path_length=0),
            uso=uso_de_ac(),
            lcr=(URL_LCR_RAIZ,),
        )
        titular = self._titular()
        transporte.respostas[URL_LCR] = _der(PADRAO.lcr())
        transporte.respostas[URL_LCR_RAIZ] = _der(
            PADRAO.lcr([ac.serial_number], emissor=PADRAO.nome_raiz, chave=PADRAO.chave_raiz)
        )
        resultado = await revogacao.consultar_cadeia(
            (titular, ac, PADRAO.raiz), conf=_conf(), agora=agora
        )
        assert resultado.situacao is SituacaoRevogacao.REVOGADA

    async def test_cadeia_indeterminada_quando_um_elo_nao_responde(self, transporte) -> None:
        transporte.respostas[URL_LCR] = _der(PADRAO.lcr())
        resultado = await revogacao.consultar_cadeia(
            (self._titular(), PADRAO.ac, PADRAO.raiz), conf=_conf(), agora=datetime.now(UTC)
        )
        assert resultado.situacao is SituacaoRevogacao.INDETERMINADA
        assert resultado.motivo == "sem_endereco_de_lcr"

    async def test_cadeia_boa(self, transporte) -> None:
        transporte.respostas[URL_LCR] = _der(PADRAO.lcr())
        resultado = await revogacao.consultar_cadeia(
            (self._titular(), PADRAO.ac), conf=_conf(), agora=datetime.now(UTC)
        )
        assert resultado.situacao is SituacaoRevogacao.BOA

    async def test_cache_tem_teto_de_entradas(self, transporte, monkeypatch) -> None:
        monkeypatch.setattr(revogacao, "MAXIMO_NO_CACHE", 1)
        transporte.respostas[URL_LCR] = _der(PADRAO.lcr())
        transporte.respostas[URL_LCR_2] = _der(PADRAO.lcr())
        agora = datetime.now(UTC)
        await revogacao.consultar(
            self._titular(lcr=(URL_LCR,)), PADRAO.ac, conf=_conf(), agora=agora
        )
        await revogacao.consultar(
            self._titular(lcr=(URL_LCR_2,)), PADRAO.ac, conf=_conf(), agora=agora
        )
        assert len(revogacao._cache) == 1


def _idp(**campos) -> x509.IssuingDistributionPoint:
    padrao = {
        "full_name": None,
        "relative_name": None,
        "only_contains_user_certs": False,
        "only_contains_ca_certs": False,
        "only_some_reasons": None,
        "indirect_crl": False,
        "only_contains_attribute_certs": False,
    }
    padrao.update(campos)
    return x509.IssuingDistributionPoint(**padrao)


class TestEscopoDaLcr:
    """LCR parcial ou delta não diz "não revogado" sobre quem está fora dela (RFC 5280, 5.2.4 e 5.2.5)."""

    async def _consultar(
        self, transporte, certificado, emissor, extensoes, chave_lcr=None, nome_lcr=None
    ):
        transporte.respostas[URL_LCR] = _der(
            PADRAO.lcr(extensoes=extensoes, chave=chave_lcr, emissor=nome_lcr)
        )
        return await revogacao.consultar(
            certificado, emissor, conf=_conf(), agora=datetime.now(UTC)
        )

    @pytest.mark.parametrize(
        ("extensoes", "motivo"),
        [
            ([(_idp(only_contains_ca_certs=True), True)], "lcr_fora_do_escopo"),
            ([(_idp(only_contains_attribute_certs=True), True)], "lcr_fora_do_escopo"),
            (
                [(_idp(full_name=[x509.UniformResourceIdentifier("http://outra/ac.crl")]), True)],
                "lcr_fora_do_escopo",
            ),
            (
                [(_idp(only_some_reasons=frozenset({x509.ReasonFlags.key_compromise})), True)],
                "lcr_parcial_por_motivo",
            ),
            ([(_idp(indirect_crl=True), True)], "lcr_indireta"),
            ([(x509.DeltaCRLIndicator(7), True)], "lcr_delta"),
            (
                [
                    (
                        x509.UnrecognizedExtension(
                            ObjectIdentifier("1.3.6.1.4.1.99999.1"), b"\x05\x00"
                        ),
                        True,
                    )
                ],
                "lcr_extensao_critica_desconhecida",
            ),
        ],
    )
    async def test_lcr_que_nao_cobre_o_titular_e_indeterminada(
        self, transporte, extensoes, motivo
    ) -> None:
        titular = PADRAO.titular(chave_rsa(), lcr=(URL_LCR,))
        resultado = await self._consultar(transporte, titular, PADRAO.ac, extensoes)
        assert (resultado.situacao, resultado.motivo) == (SituacaoRevogacao.INDETERMINADA, motivo)

    async def test_lcr_so_de_usuario_final_nao_cobre_ac(self, transporte) -> None:
        ac = certificado_de_ac(
            sujeito=PADRAO.nome_ac,
            chave=PADRAO.chave_ac,
            emissor=PADRAO.nome_raiz,
            chave_emissor=PADRAO.chave_raiz,
            basicas=x509.BasicConstraints(ca=True, path_length=0),
            uso=uso_de_ac(),
            lcr=(URL_LCR,),
        )
        resultado = await self._consultar(
            transporte,
            ac,
            PADRAO.raiz,
            [(_idp(only_contains_user_certs=True), True)],
            chave_lcr=PADRAO.chave_raiz,
            nome_lcr=PADRAO.nome_raiz,
        )
        assert resultado.motivo == "lcr_fora_do_escopo"

    async def test_certificado_sem_restricoes_basicas_conta_como_usuario_final(
        self, transporte
    ) -> None:
        chave = chave_rsa()
        sem_basicas = (
            x509.CertificateBuilder()
            .subject_name(nome("Empresa Teste LTDA"))
            .issuer_name(PADRAO.nome_ac)
            .public_key(chave.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(days=1))
            .not_valid_after(datetime.now(UTC) + timedelta(days=30))
            .add_extension(pontos_de_lcr((URL_LCR,)), critical=False)
            .sign(PADRAO.chave_ac, PADRAO.raiz.signature_hash_algorithm)  # type: ignore[arg-type]
        )
        resultado = await self._consultar(
            transporte, sem_basicas, PADRAO.ac, [(_idp(only_contains_ca_certs=True), True)]
        )
        assert resultado.motivo == "lcr_fora_do_escopo"

    async def test_lcr_com_escopo_que_cobre_o_titular_responde(self, transporte) -> None:
        titular = PADRAO.titular(chave_rsa(), lcr=(URL_LCR,))
        idp = _idp(
            full_name=[x509.UniformResourceIdentifier(URL_LCR)], only_contains_user_certs=True
        )
        resultado = await self._consultar(transporte, titular, PADRAO.ac, [(idp, True)])
        assert resultado.situacao is SituacaoRevogacao.BOA


class TestBaixarHttp:
    def _pedido(self, limite: int = 1000) -> Pedido:
        return Pedido(url=URL_LCR, limite_bytes=limite, timeout_s=1.0)

    async def test_devolve_o_corpo(self) -> None:
        falso = httpx.MockTransport(lambda req: httpx.Response(200, content=b"lcr"))
        assert await revogacao.baixar_http(self._pedido(), transporte_httpx=falso) == b"lcr"

    async def test_status_diferente_de_200(self) -> None:
        falso = httpx.MockTransport(lambda req: httpx.Response(503))
        with pytest.raises(revogacao.ErroDeConsulta, match="status_503"):
            await revogacao.baixar_http(self._pedido(), transporte_httpx=falso)

    async def test_nao_segue_redirecionamento(self) -> None:
        falso = httpx.MockTransport(
            lambda req: httpx.Response(302, headers={"Location": "http://169.254.169.254/"})
        )
        with pytest.raises(revogacao.ErroDeConsulta, match="status_302"):
            await revogacao.baixar_http(self._pedido(), transporte_httpx=falso)

    async def test_aborta_ao_passar_do_limite(self) -> None:
        falso = httpx.MockTransport(lambda req: httpx.Response(200, content=b"x" * 2048))
        with pytest.raises(revogacao.ErroDeConsulta, match="lcr_grande_demais"):
            await revogacao.baixar_http(self._pedido(limite=1000), transporte_httpx=falso)

    async def test_o_tempo_vale_para_o_download_inteiro(self) -> None:
        """Servidor que manda um pedaço por vez, cada um dentro do tempo do `httpx`, não segura a requisição."""

        async def gotas():
            while True:
                await asyncio.sleep(0.02)
                yield b"x"

        falso = httpx.MockTransport(lambda req: httpx.Response(200, content=gotas()))
        pedido = Pedido(url=URL_LCR, limite_bytes=10_000, timeout_s=0.2)
        with pytest.raises(revogacao.ErroDeConsulta, match="tempo_esgotado"):
            await revogacao.baixar_http(pedido, transporte_httpx=falso)


# ---------------------------------------------------------------------------
# Conferência (cache) e política no envio e no uso
# ---------------------------------------------------------------------------


class TestConferencia:
    async def test_indeterminada_fica_so_o_tempo_do_cache_de_falha(self) -> None:
        chave = chave_rsa()
        a1 = _a1(PADRAO.titular(chave), chave)
        conf = _conf(certificado_revogacao_cache_falha_s=10)
        primeira, executada = await conferencia.conferir(a1, conf=conf, agora=AGORA)
        assert executada and primeira.revogacao is SituacaoRevogacao.INDETERMINADA
        assert primeira.raiz_sintetica
        mesma, executada = await conferencia.conferir(
            a1, conf=conf, agora=AGORA + timedelta(seconds=5)
        )
        assert mesma is primeira and not executada
        _, executada = await conferencia.conferir(
            a1, conf=conf, agora=AGORA + timedelta(seconds=11)
        )
        assert executada
        _, executada = await conferencia.conferir(
            a1, conf=conf, agora=AGORA + timedelta(seconds=12), usar_cache=False
        )
        assert executada

    async def test_cache_nunca_passa_do_vencimento_da_ac(self) -> None:
        """Conferência guardada perto do fim da AC vale só até ele, mesmo com o prazo do cache mais longo."""
        certificado, chave, ac = _titular_de_ac_curta()
        a1 = _a1(certificado, chave, (ac,))
        fim = ac.not_valid_after_utc
        guardada, _ = await conferencia.conferir(
            a1, conf=_conf(certificado_revogacao_cache_falha_s=60), agora=fim - timedelta(seconds=5)
        )
        assert guardada.valido_ate == fim
        with pytest.raises(ErroCadeia, match="está vencida"):
            await conferencia.conferir(a1, conf=_conf(), agora=fim)

    async def test_revogado_levanta_com_codigo(self, transporte) -> None:
        chave = chave_rsa()
        certificado = PADRAO.titular(chave, lcr=(URL_LCR,))
        transporte.respostas[URL_LCR] = _der(PADRAO.lcr([certificado.serial_number]))
        with pytest.raises(conferencia.CertificadoRevogado) as erro:
            await conferencia.conferir(_a1(certificado, chave), conf=_conf())
        assert erro.value.codigo == "CERTIFICADO_REVOGADO"

    async def test_cache_tem_teto_de_entradas(self, monkeypatch) -> None:
        monkeypatch.setattr(conferencia, "MAXIMO_NO_CACHE", 1)
        for _ in range(2):
            chave = chave_rsa()
            await conferencia.conferir(_a1(PADRAO.titular(chave), chave), conf=_conf())
        assert len(conferencia._cache) == 1


async def _tenant(cliente, slug: str) -> dict:
    resposta = await cliente.post("/v1/tenants", json={"slug": slug, "nome": f"{slug} LTDA"})
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def _enviar(cliente, tenant: dict, pfx: bytes):
    return await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", pfx, "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers={"X-API-Key": tenant["api_key"]},
    )


async def _eventos(sessao, acao: str) -> list[tuple[str | None, dict | None]]:
    linhas = await sessao.execute(
        select(AuditoriaEvento.resultado, AuditoriaEvento.detalhe).where(
            AuditoriaEvento.acao == acao
        )
    )
    return [tuple(linha) for linha in linhas.all()]


class TestEnvio:
    async def test_autoassinado_e_recusado_com_codigo_e_nada_e_guardado(
        self, cliente, sessao_db
    ) -> None:
        tenant = await _tenant(cliente, "icp-autoassinado")
        chave = chave_rsa()
        certificado = PADRAO.titular(chave, emissor=nome("Qualquer Um"), chave_emissor=chave)
        resposta = await _enviar(cliente, tenant, _pfx(certificado, chave, cas=()))
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_CADEIA_INVALIDA"
        total = await sessao_db.execute(select(TenantCertificate.id))
        assert total.all() == []

    async def test_revogado_e_recusado(self, cliente, transporte) -> None:
        tenant = await _tenant(cliente, "icp-revogado")
        chave = chave_rsa()
        certificado = PADRAO.titular(chave, lcr=(URL_LCR,))
        transporte.respostas[URL_LCR] = _der(PADRAO.lcr([certificado.serial_number]))
        resposta = await _enviar(cliente, tenant, _pfx(certificado, chave))
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_REVOGADO"

    async def test_lcr_fora_do_ar_aceita_com_aviso_e_trilha(
        self, cliente, sessao_db, transporte, caplog
    ) -> None:
        tenant = await _tenant(cliente, "icp-indeterminado")
        chave = chave_rsa()
        ac = _lcrs_boas(transporte)
        transporte.respostas[URL_LCR] = httpx.ConnectError("fora do ar")
        with caplog.at_level(logging.WARNING, logger="app.certificates.service"):
            resposta = await _enviar(
                cliente, tenant, _pfx(PADRAO.titular(chave, lcr=(URL_LCR,)), chave, cas=(ac,))
            )
        assert resposta.status_code == 201, resposta.text
        assert any(r.message == "certificado_revogacao_indeterminada" for r in caplog.records)
        assert await _eventos(sessao_db, "certificado.conferencia_envio") == [
            ("INDETERMINADA", {"motivo": "indisponivel"})
        ]

    async def test_lcr_boa_fica_na_trilha(self, cliente, sessao_db, transporte) -> None:
        tenant = await _tenant(cliente, "icp-boa")
        chave = chave_rsa()
        ac = _lcrs_boas(transporte)
        resposta = await _enviar(
            cliente, tenant, _pfx(PADRAO.titular(chave, lcr=(URL_LCR,)), chave, cas=(ac,))
        )
        assert resposta.status_code == 201, resposta.text
        assert await _eventos(sessao_db, "certificado.conferencia_envio") == [
            ("BOA", {"motivo": "fora_da_lcr"})
        ]


class TestEnvioECpf:
    async def test_e_cpf_entra_e_so_o_cpf_e_guardado_ou_mostrado(
        self, cliente, sessao_db, transporte, caplog
    ) -> None:
        tenant = await _tenant(cliente, "icp-ecpf")
        chave = chave_rsa()
        ac = _lcrs_boas(transporte)
        certificado = PADRAO.titular(
            chave, cnpj=None, san_valor=campo_pf(), san_oid=OID_DADOS_PF, lcr=(URL_LCR,)
        )
        with caplog.at_level(logging.DEBUG):
            resposta = await _enviar(cliente, tenant, _pfx(certificado, chave, cas=(ac,)))
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["cnpj"] is None
        linha = (await sessao_db.execute(select(TenantCertificate))).scalar_one()
        eventos = (await sessao_db.execute(select(AuditoriaEvento.detalhe))).scalars().all()
        guardado = repr(
            [
                getattr(linha, c.key)
                for c in TenantCertificate.__table__.columns
                if c.key != "pfx_selado"
            ]
        )
        textos = resposta.text + guardado + repr(eventos) + caplog.text
        for dado in (NASCIMENTO, NIS, RG):
            assert dado not in textos


class TestUso:
    async def _guardado(self, sessao, pfx: bytes) -> TenantCertificate:
        """Linha gravada **como antes da ADR 0040**: selada direto, sem passar pela conferência do envio."""
        from app.core.config import get_settings

        from tests.test_admin_dlq import criar_tenant

        tenant = await criar_tenant(sessao, f"legado-{uuid.uuid4().hex[:8]}")
        a1 = CertificadoA1.de_pfx(pfx, SENHA)
        registro = TenantCertificate(
            tenant_id=tenant.id,
            apelido="legado",
            cnpj=a1.cnpj,
            valido_de=a1.valido_de,
            valido_ate=a1.valido_ate,
            fingerprint_sha256=a1.fingerprint_sha256,
            pfx_selado=selar_pfx(
                pfx, tenant_id=tenant.id, chave=get_settings().master_key(), senha=SENHA
            ),
            ativo=True,
        )
        sessao.add(registro)
        # Confirmado: o uso audita a conferência indeterminada em transação própria (`registrar_a_parte`), que enxerga
        # o tenant só depois do commit (como numa requisição, em que o tenant já existe).
        await sessao.commit()
        return registro

    async def _usos(self, sessao, registro) -> list[tuple[bool, str | None]]:
        linhas = await sessao.execute(
            select(CertificadoUso.sucesso, CertificadoUso.erro_tipo).where(
                CertificadoUso.certificado_id == registro.id
            )
        )
        return [tuple(linha) for linha in linhas.all()]

    async def test_legado_fora_da_icp_para_de_assinar_na_primeira_conferencia(
        self, sessao_db
    ) -> None:
        chave = chave_rsa()
        certificado = PADRAO.titular(chave, emissor=nome("Qualquer Um"), chave_emissor=chave)
        registro = await self._guardado(sessao_db, _pfx(certificado, chave, cas=()))
        with pytest.raises(ErroCadeia):
            await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
        assert await self._usos(sessao_db, registro) == [(False, "ErroCadeia")]

    async def test_legado_da_icp_segue_e_conferencia_indeterminada_fica_na_trilha(
        self, sessao_db
    ) -> None:
        chave = chave_rsa()
        registro = await self._guardado(sessao_db, _pfx(PADRAO.titular(chave), chave))
        for _ in range(2):
            await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
        # A conferência rodou uma vez (a segunda abertura usou o cache): um evento, dois usos.
        assert await _eventos(sessao_db, "certificado.conferencia_uso") == [
            ("INDETERMINADA", {"motivo": "sem_endereco_de_lcr"})
        ]
        assert await self._usos(sessao_db, registro) == [(True, None), (True, None)]

    async def test_titular_vencido_com_conferencia_em_cache_nao_assina(
        self, sessao_db, monkeypatch
    ) -> None:
        """O prazo do cache da conferência ignora a folha; quem barra o A1 vencido é a checagem de toda abertura."""
        from app.certificates import cofre
        from app.certificates.cofre import ErroCertificado

        chave = chave_rsa()
        certificado = PADRAO.titular(chave, dias_validade=10)
        registro = await self._guardado(sessao_db, _pfx(certificado, chave))
        await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
        assert len(conferencia._cache) == 1

        depois = certificado.not_valid_after_utc + timedelta(days=1)

        class Relogio(datetime):
            @classmethod
            def now(cls, tz=None):  # type: ignore[override]
                return depois

        monkeypatch.setattr(cofre, "datetime", Relogio)
        with pytest.raises(ErroCertificado) as erro:
            await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
        assert erro.value.codigo == "CERTIFICADO_VENCIDO"
        assert await self._usos(sessao_db, registro) == [
            (True, None),
            (False, "CertificadoExpirado"),
        ]

    async def test_uso_com_lcr_boa_nao_gera_evento(self, sessao_db, transporte) -> None:
        chave = chave_rsa()
        ac = _lcrs_boas(transporte)
        registro = await self._guardado(
            sessao_db, _pfx(PADRAO.titular(chave, lcr=(URL_LCR,)), chave, cas=(ac,))
        )
        await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
        assert await _eventos(sessao_db, "certificado.conferencia_uso") == []
        assert await self._usos(sessao_db, registro) == [(True, None)]

    async def test_revogado_depois_do_envio_para_de_assinar(self, sessao_db, transporte) -> None:
        chave = chave_rsa()
        certificado = PADRAO.titular(chave, lcr=(URL_LCR,))
        transporte.respostas[URL_LCR] = _der(PADRAO.lcr([certificado.serial_number]))
        registro = await self._guardado(sessao_db, _pfx(certificado, chave))
        with pytest.raises(conferencia.CertificadoRevogado):
            await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
        assert await self._usos(sessao_db, registro) == [(False, "CertificadoRevogado")]

    async def test_sem_raiz_sintetica_nao_avisa_raiz_sintetica(self, sessao_db, caplog) -> None:
        registro = await self._guardado(
            sessao_db, _pfx(PADRAO.titular(chave := chave_rsa()), chave)
        )
        resultado = conferencia.Conferencia(
            revogacao=SituacaoRevogacao.BOA,
            motivo="fora_da_lcr",
            raiz_sintetica=False,
            valido_ate=AGORA,
        )
        with caplog.at_level(logging.WARNING, logger="app.certificates.service"):
            await certificados._registrar_conferencia(
                sessao_db, registro, resultado, momento="envio"
            )
        assert not [r for r in caplog.records if r.message == "certificado_com_raiz_sintetica"]


def test_pacote_oficial_entra_na_imagem() -> None:
    """O runtime lê o pacote de ACs do caminho padrão: ele precisa estar na imagem, no mesmo lugar."""
    from scripts.imagem_docker import Imagem

    assert Imagem.do_repositorio().mesmo_lugar(Settings().certificado_icp_pacote)


def test_pacote_oficial_confere_com_o_hash_oficial_publicado() -> None:
    """O SHA-512 padrão é o do `hashsha512.txt` oficial que veio junto com o pacote (ITI)."""
    pasta = Path(Settings().certificado_icp_pacote).parent
    oficial = (pasta / "hashsha512.txt").read_text(encoding="ascii").split()[0].lower()
    assert oficial == Settings().certificado_icp_pacote_sha512
    assert hashlib.sha512((pasta / "ACcompactado.zip").read_bytes()).hexdigest() == oficial


def test_raiz_sintetica_em_producao_recusa_o_arranque() -> None:
    """A recusa vem antes da primeira conferência: o processo não sobe (`validar_ambiente_de_execucao`)."""
    from app.core.config import validar_ambiente_de_execucao

    with pytest.raises(ValueError, match="CERTIFICADO_RAIZES_SINTETICAS_PEM"):
        validar_ambiente_de_execucao(
            Settings(
                environment="production",
                nfse_adapter="sefin",
                simulacao_fiscal_habilitada=False,
                certificado_raizes_sinteticas_pem=PADRAO.raiz_pem,
            )
        )
    validar_ambiente_de_execucao(
        Settings(
            environment="production",
            nfse_adapter="sefin",
            simulacao_fiscal_habilitada=False,
            admin_bootstrap_aberto=False,
            admin_api_key=None,
            certificado_raizes_sinteticas_pem="",
        )
    )
