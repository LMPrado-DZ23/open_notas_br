"""Adapter da SEFIN Nacional (emissão, consulta, eventos) e do ADN (distribuição).

Desenho: uma interface (`SefinAdapter`) com duas implementações — o cliente real e
um dublê para teste/desenvolvimento offline. Quem emite nunca importa `httpx`.

Contrato confirmado na implementação de referência (ver `docs/REFERENCIAS.md`):

- emissão: ``POST {sefin}/nfse`` com ``{"dpsXmlGZipB64": ...}`` →
  ``{"chaveAcesso": ..., "nfseXmlGZipB64": ...}``
- consulta de DPS: ``GET {sefin}/dps/{id}`` → 404 com `E2404` quando não existe; `id` sem o literal `DPS` (`_id_na_url`)
- consulta de NFS-e: ``GET {sefin}/nfse/{chave}``
- evento: ``POST {sefin}/nfse/{chave}/eventos`` com
  ``{"pedidoRegistroEventoXmlGZipB64": ...}``
- ADN: ``GET {adn}/contribuintes/DFe/{nsu}?lote=true`` →
  ``{"StatusProcessamento": ..., "LoteDFe": [...]}``

**Versão do leiaute** (ADR 0017): o cliente nasce com uma versão. No 1.02 de produção as bases são as do "Ambiente 2"
(`https://sefin.nfse.gov.br/v2`, e `/v2` no lugar de `/contribuintes` no ADN) e as rotas relativas são as mesmas do
1.01 — inferência, porque o Swagger v2 exige certificado de cliente (`PENDENCIA_ROTAS_V2`). A Produção Restrita atende
o 1.02 nos endereços de sempre, sem `/v2`. O cliente **recusa**
documento de outra versão antes de abrir conexão: DPS 1.02 no endpoint 1.01 (ou o contrário) seria rejeição certa
(E0001/E1825, "prazo de aceitação da versão do leiaute") e, pior, gastaria a tentativa.

A autenticação é **mTLS com certificado A1**: não há token, header de API key nem
OAuth. Sem certificado válido, o aperto de mão TLS falha e o erro é classificado
como `AUTENTICACAO`, não como indisponibilidade.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol, runtime_checkable
from xml.sax.saxutils import escape

import httpx

from app.certificates.cofre import CertificadoA1
from app.core.ambiente import tp_amb
from app.core.config import get_settings
from app.db.models.enums import AmbienteFiscal
from app.nfse.constants import (
    GRUPO_DO_EMITENTE,
    VersaoLeiaute,
    adn_url,
    enderecos,
    sefin_url,
)
from app.nfse.errors import (
    ErroSefin,
    MensagemSefin,
    TipoErroFiscal,
    extrair_alertas,
    extrair_mensagens,
)
from app.nfse.errors import (
    extrair_cstat as _extrair_cstat,
)
from app.nfse.leiaute import perfil, versao_do_xml
from app.nfse.nota_simulada import ano_mes_da_dps
from app.nfse.nota_simulada import chave_simulada as _chave_simulada
from app.nfse.nota_simulada import nfse_da_dps as _nfse_de_dps
from app.nfse.transport import (
    TIMEOUT_CONSULTA,
    TIMEOUT_LEITURA,
    ResultadoHTTP,
    criar_cliente,
    erro_http,
    executar,
    gzip_b64,
    ungzip_b64,
)

logger = logging.getLogger(__name__)

#: Namespace do XML de NFS-e (mesmo da DPS).
NS_NFSE_MOCK = "http://www.sped.fazenda.gov.br/nfse"

#: "Não foi gerada uma NFS-e com o identificador de DPS informado" (`docs/REFERENCIAS.md`, §11).
CODIGO_DPS_SEM_NOTA = "E2404"

#: Pendência nomeada: a página oficial das APIs (`F-ADN-APIS-ENDERECOS-20261231`) não lista a do DANFSe e o manual do
#: ADN v2.1 só dá a rota relativa. Sem fonte da base, a consulta nasce desligada.
PENDENCIA_ROTA_DANFSE = (
    "a base da rota /danfse/{chaveAcesso} não tem fonte oficial versionada: o manual do ADN v2.1, seção 1.5.2, dá só a "
    "rota relativa; a consulta só sai com a base configurada pelo operador"
)


# ---------------------------------------------------------------------------
# Resultados
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class RespostaEmissao:
    """NFS-e devolvida pela SEFIN (ou pelo dublê)."""

    chave_acesso: str
    nfse_xml: bytes
    id_dps: str | None = None
    alertas: list[MensagemSefin] = field(default_factory=list)
    data_processamento: str | None = None
    #: `cStat` da NFS-e devolvida (`100` = autorizada). Sem ele, "autorizada" só era legível dentro
    #: do XML guardado e não dava para filtrar por código de retorno (§78).
    codigo_status: str | None = None
    bruto: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class RespostaEvento:
    """Evento registrado (ex.: cancelamento)."""

    evento_xml: bytes
    data_processamento: str | None = None


@dataclass(slots=True)
class DocumentoDistribuido:
    """Item de `LoteDFe` do ADN."""

    nsu: int | None
    chave_acesso: str | None
    tipo_documento: str
    tipo_evento: str | None
    xml: bytes | None
    data_geracao: str | None = None


@dataclass(slots=True)
class LoteDistribuicao:
    """Resposta de distribuição do ADN.

    `status` é `DOCUMENTOS_LOCALIZADOS`, `NENHUM_DOCUMENTO_LOCALIZADO` ou
    `REJEICAO`. O HTTP status não decide: o corpo decide.
    """

    status: str
    documentos: list[DocumentoDistribuido] = field(default_factory=list)
    alertas: list[MensagemSefin] = field(default_factory=list)


@dataclass(slots=True)
class AliquotaMunicipal:
    """Alíquota cadastrada pelo município no Sistema Nacional."""

    encontrado: bool | None
    aliquota: str | None = None
    mensagem: str | None = None


# ---------------------------------------------------------------------------
# Interface
# ---------------------------------------------------------------------------
@runtime_checkable
class SefinAdapter(Protocol):
    """O que o motor de emissão precisa do mundo externo."""

    ambiente: AmbienteFiscal

    def emitir(self, dps_assinada: bytes) -> RespostaEmissao: ...

    def consultar_dps(self, id_dps: str) -> str | None: ...

    def consultar_nfse(self, chave: str) -> RespostaEmissao: ...

    def registrar_evento(
        self, chave: str, pedido_assinado: bytes, *, operacao: str = "o evento"
    ) -> RespostaEvento: ...

    def consultar_evento(self, chave: str, tipo: str, n_seq: int = 1) -> bytes | None: ...

    def distribuicao_dfe(
        self, nsu: int, *, cnpj_consulta: str | None = None
    ) -> LoteDistribuicao: ...

    def eventos_nfse(self, chave: str) -> LoteDistribuicao: ...

    def fechar(self) -> None: ...


def _get(dados: Any, chave: str) -> Any:
    """Busca campo por nome, ignorando diferença de maiúscula/minúscula."""
    if not isinstance(dados, dict):
        return None
    alvo = chave.lower()
    for nome, valor in dados.items():
        if str(nome).lower() == alvo:
            return valor
    return None


def _decodificar_xml(valor: Any) -> bytes | None:
    """Decodifica `ArquivoXml` do ADN, que vem comprimido em base64."""
    if not valor or not isinstance(valor, str):
        return None
    try:
        return ungzip_b64(valor)
    except ErroSefin:
        return valor.encode("utf-8", errors="replace")


def _sefin_nega_a_dps(resultado: ResultadoHTTP) -> bool:
    """A SEFIN afirma que a DPS não gerou nota: 404 com o envelope de erro dela e só o código `E2404`.

    Resposta real de 25/11/2026 (`docs/REFERENCIAS.md`, §11): `{"tipoAmbiente", "dataHoraProcessamento", "erro": {"codigo":
    "E2404", "descricao"}}`. O mesmo servidor responde 404 em HTML a rota inexistente (§11.2), e isso não diz nada da DPS.
    `tipoAmbiente` veio 0 nessa resposta e não entra na decisão.
    """
    return _codigos_do_404(resultado) == [CODIGO_DPS_SEM_NOTA]


def _codigos_do_404(resultado: ResultadoHTTP) -> list[str | None]:
    """Os códigos do envelope de erro da SEFIN num 404; vazio quando a resposta não é um 404 ou não tem o envelope."""
    if resultado.status_code != 404:
        return []
    erro = _get(resultado.json, "erro") or _get(resultado.json, "erros")
    return [mensagem.codigo for mensagem in extrair_mensagens({"erro": erro})]


def _id_na_url(id_dps: str) -> str:
    """O identificador da DPS como a API o espera em `/dps/{id}`: as 42 posições, sem o literal `DPS` do atributo `Id`.

    Fonte: manual das APIs, §1.2.1, "identificador da DPS (Código IBGE do Município Emissor (7), Tipo de Inscrição (1),
    Inscrição Federal (14 [...]), Série DPS (5), Núm. DPS (15)", igual na v2.0 (`F-ADN-MANUAL-MUNICIPIOS-2.0`, produção) e
    na v2.1 (`F-ADN-MANUAL-MUNICIPIOS-2.1-PRODREST`, Produção Restrita).
    """
    return id_dps.removeprefix("DPS")


# ---------------------------------------------------------------------------
# Cliente real
# ---------------------------------------------------------------------------
class SefinNacionalClient:
    """Cliente HTTP da SEFIN Nacional e do ADN, com mTLS."""

    def __init__(
        self,
        ambiente: AmbienteFiscal,
        certificado: CertificadoA1 | None = None,
        *,
        versao_leiaute: VersaoLeiaute,
        base_url: str | None = None,
        adn_base_url: str | None = None,
        danfse_base_url: str | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout_leitura: float = TIMEOUT_LEITURA,
        permitir_host_nao_oficial: bool = False,
    ) -> None:
        self.ambiente = ambiente
        self.certificado = certificado
        self.versao_leiaute = VersaoLeiaute(versao_leiaute)
        # Recusa já na construção o par (ambiente, versão) sem endpoint cadastrado (homologação 1.01).
        registro = enderecos(ambiente, self.versao_leiaute)
        configuracao = get_settings()
        if permitir_host_nao_oficial and (
            configuracao.is_production or ambiente is AmbienteFiscal.PRODUCAO
        ):
            raise ValueError("override de host SEFIN não é permitido em produção")
        self.base_url = (base_url or sefin_url(ambiente, self.versao_leiaute)).rstrip("/")
        self.adn_base_url = (adn_base_url or adn_url(ambiente, self.versao_leiaute)).rstrip("/")
        self.prefixo_adn_contribuintes = registro.prefixo_adn_contribuintes
        #: Sem valor derivado: a base da API do DANFSe não tem fonte (`PENDENCIA_ROTA_DANFSE`), só a do operador.
        self.danfse_base_url = (danfse_base_url or "").rstrip("/")
        self.permitir_host_nao_oficial = permitir_host_nao_oficial
        self.hosts_override_allowlist = tuple(
            host.strip()
            for host in configuracao.sefin_hosts_override_allowlist.split(",")
            if host.strip()
        )
        self._cliente = criar_cliente(
            certificado, transport=transport, timeout_leitura=timeout_leitura
        )

    # -- ciclo de vida -------------------------------------------------
    def fechar(self) -> None:
        self._cliente.close()

    def __enter__(self) -> SefinNacionalClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.fechar()

    def __repr__(self) -> str:
        return f"<SefinNacionalClient {self.ambiente.value} {self.versao_leiaute.value} {self.base_url}>"

    # -- helpers -------------------------------------------------------
    @property
    def ambiente_tpamb(self) -> str:
        return tp_amb(self.ambiente)

    @property
    def leiaute_vigente(self) -> str:
        return perfil(self.versao_leiaute).sufixo

    def _conferir_versao(self, xml: bytes, documento: str) -> None:
        """Documento de versão diferente da do cliente não sai: iria ao endpoint de outro leiaute."""
        versao = versao_do_xml(xml)
        if versao is not self.versao_leiaute:
            raise ErroSefin(
                TipoErroFiscal.VALIDACAO_LOCAL,
                f"{documento} no leiaute {versao.value} não pode ir ao endpoint do leiaute "
                f"{self.versao_leiaute.value} ({self.base_url})",
                ambiente=self.ambiente_tpamb,
            )

    def _chamar(
        self,
        metodo: str,
        url: str,
        operacao: str,
        *,
        pode_ser_ambigua: bool = False,
        timeout: httpx.Timeout | float | None = None,
        **kwargs: Any,
    ) -> ResultadoHTTP:
        if timeout is not None:
            kwargs["timeout"] = timeout
        return executar(
            self._cliente,
            metodo,
            url,
            operacao=operacao,
            pode_ser_ambigua=pode_ser_ambigua,
            permitir_override=self.permitir_host_nao_oficial,
            hosts_allowlist=self.hosts_override_allowlist,
            **kwargs,
        )

    def _resposta_nfse(self, resultado: ResultadoHTTP, operacao: str) -> RespostaEmissao:
        base64_xml = _get(resultado.json, "nfseXmlGZipB64")
        if not base64_xml:
            raise ErroSefin(
                TipoErroFiscal.RESPOSTA_INVALIDA,
                f"resposta de {operacao} sem o XML da NFS-e",
                corpo=resultado.texto[:2000],
                ambiente=self.ambiente_tpamb,
            )
        bruto = {
            k: v for k, v in (resultado.json or {}).items() if str(k).lower() != "nfsexmlgzipb64"
        }
        xml_nfse = ungzip_b64(base64_xml)
        return RespostaEmissao(
            chave_acesso=str(_get(resultado.json, "chaveAcesso") or ""),
            nfse_xml=xml_nfse,
            id_dps=_get(resultado.json, "idDps"),
            alertas=extrair_alertas(resultado.json),
            data_processamento=_get(resultado.json, "dataHoraProcessamento"),
            codigo_status=_extrair_cstat(xml_nfse),
            bruto=bruto,
        )

    # -- operações -----------------------------------------------------
    def emitir(self, dps_assinada: bytes) -> RespostaEmissao:
        """``POST /nfse``: envia a DPS assinada e recebe a NFS-e gerada.

        Timeout aqui é **ambíguo**: a nota pode ter sido gerada. O chamador deve
        consultar `consultar_dps` antes de reenviar.
        """
        self._conferir_versao(dps_assinada, "DPS")
        url = f"{self.base_url}/nfse"
        resultado = self._chamar(
            "POST",
            url,
            "emitir",
            pode_ser_ambigua=True,
            json={"dpsXmlGZipB64": gzip_b64(dps_assinada)},
        )
        if resultado.status_code not in (200, 201) or not _get(resultado.json, "chaveAcesso"):
            raise erro_http(resultado, "a SEFIN recusou a DPS", ambiente=self.ambiente_tpamb)
        return self._resposta_nfse(resultado, "emitir")

    def consultar_dps(self, id_dps: str) -> str | None:
        """``GET /dps/{id}``: chave de acesso se a DPS já gerou NFS-e; ``None`` só quando a SEFIN afirma que não gerou.

        ``None`` autoriza reenviar a DPS ou emitir outra: só o 404 com o envelope de erro da SEFIN e o código `E2404` o
        dá (`_sefin_nega_a_dps`). Outro 404 é erro sem desfecho.
        """
        url = f"{self.base_url}/dps/{_id_na_url(id_dps)}"
        resultado = self._chamar("GET", url, "consultar_dps")
        if _sefin_nega_a_dps(resultado):
            return None
        if resultado.status_code not in (200, 404):
            raise erro_http(resultado, "falha ao consultar a DPS", ambiente=self.ambiente_tpamb)
        chave = _get(resultado.json, "chaveAcesso") if resultado.status_code == 200 else None
        if not chave:
            # 200 sem a chave e 404 sem o `E2404` não dizem nada, e ninguém pode reenviar por eles.
            raise ErroSefin(
                TipoErroFiscal.RESPOSTA_INVALIDA,
                f"a consulta da DPS (HTTP {resultado.status_code}) não disse se ela gerou nota",
                http_status=resultado.status_code,
                corpo=resultado.texto[:2000],
                ambiente=self.ambiente_tpamb,
            )
        return str(chave)

    def dps_existe(self, id_dps: str) -> bool:
        """``HEAD /dps/{id}``: verificação barata de existência.

        O 404 do ``HEAD`` não traz corpo, e uma rota errada responde igual: quem decide é o ``GET``.
        """
        url = f"{self.base_url}/dps/{_id_na_url(id_dps)}"
        resultado = self._chamar("HEAD", url, "dps_existe")
        if resultado.status_code == 200:
            return True
        if resultado.status_code != 404:
            raise erro_http(resultado, "falha ao consultar a DPS", ambiente=self.ambiente_tpamb)
        return self.consultar_dps(id_dps) is not None

    def consultar_nfse(self, chave: str) -> RespostaEmissao:
        """``GET /nfse/{chave}``: baixa o XML autorizado."""
        url = f"{self.base_url}/nfse/{chave}"
        resultado = self._chamar("GET", url, "consultar_nfse")
        if resultado.status_code != 200:
            raise erro_http(resultado, "falha ao consultar a NFS-e", ambiente=self.ambiente_tpamb)
        return self._resposta_nfse(resultado, "consultar_nfse")

    def registrar_evento(
        self, chave: str, pedido_assinado: bytes, *, operacao: str = "o evento"
    ) -> RespostaEvento:
        """``POST /nfse/{chave}/eventos``: registra pedido de evento."""
        self._conferir_versao(pedido_assinado, "pedido de evento")
        url = f"{self.base_url}/nfse/{chave}/eventos"
        resultado = self._chamar(
            "POST",
            url,
            "evento",
            pode_ser_ambigua=True,
            json={"pedidoRegistroEventoXmlGZipB64": gzip_b64(pedido_assinado)},
        )
        base64_xml = _get(resultado.json, "eventoXmlGZipB64")
        if resultado.status_code not in (200, 201) or not base64_xml:
            raise erro_http(
                resultado,
                f"a SEFIN recusou {operacao}",
                ambiente=self.ambiente_tpamb,
            )
        return RespostaEvento(
            evento_xml=ungzip_b64(base64_xml),
            data_processamento=_get(resultado.json, "dataHoraProcessamento"),
        )

    def consultar_evento(self, chave: str, tipo: str, n_seq: int = 1) -> bytes | None:
        """``GET /nfse/{chave}/eventos/{tipo}/{nSeq}``: ``None`` só no 404 com o envelope de erro da SEFIN.

        O 404 em HTML ou sem corpo é o de rota errada (`docs/REFERENCIAS.md`, §11.2) e não diz que o evento não existe. O
        código do evento inexistente nesta rota não está registrado em fonte nenhuma: qualquer código do envelope serve (o
        E2240 dos manuais é da API do ADN).
        """
        url = f"{self.base_url}/nfse/{chave}/eventos/{tipo}/{n_seq}"
        resultado = self._chamar("GET", url, "consultar_evento")
        if any(_codigos_do_404(resultado)):
            return None
        base64_xml = _get(resultado.json, "eventoXmlGZipB64")
        if resultado.status_code != 200 or not base64_xml:
            raise erro_http(resultado, "falha ao consultar o evento", ambiente=self.ambiente_tpamb)
        return ungzip_b64(base64_xml)

    def distribuicao_dfe(self, nsu: int, *, cnpj_consulta: str | None = None) -> LoteDistribuicao:
        """ADN ``GET {prefixo}/DFe/{nsu}?lote=true``: até 50 documentos (`/contribuintes` ou `/v2`)."""
        parametros: dict[str, str] = {"lote": "true"}
        if cnpj_consulta:
            parametros["cnpjConsulta"] = cnpj_consulta
        url = f"{self.adn_base_url}{self.prefixo_adn_contribuintes}/DFe/{nsu}"
        resultado = self._chamar("GET", url, "adn_dfe", params=parametros)
        return self._lote_adn(resultado, "adn_dfe")

    def eventos_nfse(self, chave: str) -> LoteDistribuicao:
        """ADN ``GET {prefixo}/NFSe/{chave}/Eventos``."""
        url = f"{self.adn_base_url}{self.prefixo_adn_contribuintes}/NFSe/{chave}/Eventos"
        resultado = self._chamar("GET", url, "adn_eventos")
        return self._lote_adn(resultado, "adn_eventos")

    def danfse(self, chave: str) -> bytes | None:
        """ADN ``GET /danfse/{chaveAcesso}``: o PDF oficial do DANFSe, ou ``None`` se o ADN não tem a NFS-e.

        Fonte: manual "Guia para utilização das APIs do ADN" v2.1 (`sources/oficiais/adn-distribuicao-2026-12-13/
        prod-res-manual-municipios-apis-adn-snnfse-v2-1-20261123.pdf`), seção 1.5.2, item a: a API "retorna o PDF da
        NFS-e correspondente à chave de acesso informada". O manual dá a rota relativa e não a base
        (`PENDENCIA_ROTA_DANFSE`): sem `danfse_base_url` do operador, a recusa é local e nada sai.
        """
        if not self.danfse_base_url:
            raise ErroSefin(
                TipoErroFiscal.VALIDACAO_LOCAL, PENDENCIA_ROTA_DANFSE, ambiente=self.ambiente_tpamb
            )
        url = f"{self.danfse_base_url}/danfse/{chave}"
        resultado = self._chamar("GET", url, "adn_danfse", timeout=TIMEOUT_CONSULTA)
        if resultado.status_code == 404:
            return None
        if resultado.status_code != 200:
            raise erro_http(resultado, "o ADN recusou o DANFSe", ambiente=self.ambiente_tpamb)
        if not resultado.conteudo.startswith(b"%PDF"):
            raise ErroSefin(
                TipoErroFiscal.RESPOSTA_INVALIDA,
                "o ADN respondeu ao DANFSe sem um PDF",
                corpo=resultado.texto[:200],
                ambiente=self.ambiente_tpamb,
            )
        return resultado.conteudo

    def _lote_adn(self, resultado: ResultadoHTTP, operacao: str) -> LoteDistribuicao:
        """Interpreta `LoteDistribuicaoNSUResponse`.

        O ADN responde 400/404 **com corpo normal**; o que vale é
        `StatusProcessamento`. Sem esse campo, a resposta não é do serviço.
        """
        status = _get(resultado.json, "StatusProcessamento")
        if not isinstance(status, str):
            if resultado.status_code < 400:
                raise ErroSefin(
                    TipoErroFiscal.RESPOSTA_INVALIDA,
                    f"resposta inesperada do ADN (HTTP {resultado.status_code})",
                    corpo=resultado.texto[:2000],
                    ambiente=self.ambiente_tpamb,
                )
            raise erro_http(resultado, "o ADN recusou a consulta", ambiente=self.ambiente_tpamb)

        status_normalizado = status.upper()
        if status_normalizado == "REJEICAO":
            mensagens = extrair_mensagens(_get(resultado.json, "Erros") or [])
            if not mensagens:
                # Caso real observado: o ADN devolve `REJEICAO` com `Erros: []` e a
                # causa vem em `TipoConsulta` (ex.: "InscricaoCertificado" — o NSU
                # consultado não pertence a este certificado). Sem surfacing desse
                # campo, a mensagem vira "recusou sem informar motivo" e o operador
                # não tem por onde começar. Ver docs/REFERENCIAS.md §11.
                tipo_consulta = _get(resultado.json, "TipoConsulta")
                detalhe = (
                    f"; TipoConsulta={tipo_consulta}" if isinstance(tipo_consulta, str) else ""
                )
                mensagens = [
                    MensagemSefin(
                        None,
                        f"o ADN recusou sem detalhar o motivo (HTTP "
                        f"{resultado.status_code}{detalhe}). "
                        "TipoConsulta indica a consulta recusada — "
                        "InscricaoCertificado sugere que o NSU/escopo não pertence "
                        "a este certificado.",
                    )
                ]
            raise ErroSefin(
                TipoErroFiscal.REJEICAO,
                "o ADN recusou a consulta",
                mensagens,
                http_status=resultado.status_code,
                corpo=resultado.texto[:2000],
                ambiente=self.ambiente_tpamb,
            )

        documentos: list[DocumentoDistribuido] = []
        for item in _get(resultado.json, "LoteDFe") or []:
            nsu_bruto = _get(item, "NSU")
            tipo_evento = _get(item, "TipoEvento")
            documentos.append(
                DocumentoDistribuido(
                    nsu=int(nsu_bruto) if nsu_bruto is not None else None,
                    chave_acesso=_get(item, "ChaveAcesso"),
                    tipo_documento=str(_get(item, "TipoDocumento") or "").upper(),
                    tipo_evento=str(tipo_evento).upper() if tipo_evento else None,
                    xml=_decodificar_xml(_get(item, "ArquivoXml")),
                    data_geracao=_get(item, "DataHoraGeracao"),
                )
            )

        return LoteDistribuicao(
            status=status_normalizado,
            documentos=documentos,
            alertas=extrair_mensagens(_get(resultado.json, "Alertas") or []),
        )

    def aliquota_municipal(
        self, c_mun: str, c_trib_nac: str, competencia: date
    ) -> AliquotaMunicipal:
        """ADN ``GET /parametrizacao/{municipio}/{servico}/{competencia}/aliquota``.

        O serviço precisa de **nove dígitos** no formato observado
        (``cTribNac`` de 6 + ``.000``). Sem esse cadastro a SEFIN recusa a DPS com
        E0312, então esta consulta evita uma rejeição previsível.

        **[CONFIRMADO] que este caminho NÃO existe** (probe de 2026-11-25 com
        certificado A1 ICP-Brasil real contra o ADN de homologação): o servidor
        respondeu HTTP 404 com página IIS, ou seja, rota inexistente — não é
        "não encontrado" de domínio.

        Consequência: qualquer chamada aqui devolve 404 e não traz alíquota. A
        consulta de parametrização precisa do caminho correto, que segue
        **[A VALIDAR]** contra o manual do ADN. Enquanto isso, quem precisa da
        alíquota deve informá-la na configuração fiscal do tenant, em vez de
        depender desta consulta.
        """
        url = (
            f"{self.adn_base_url}/parametrizacao/{c_mun}/"
            f"{c_trib_nac}.000/{competencia.isoformat()}/aliquota"
        )
        resultado = self._chamar("GET", url, "parametrizacao", timeout=TIMEOUT_CONSULTA)
        status = resultado.status_code
        if status in (401, 403, 429, 495, 496) or status >= 500:
            raise erro_http(resultado, "o ADN recusou a consulta", ambiente=self.ambiente_tpamb)
        if status == 200:
            aliquota = _get(resultado.json, "aliquota") or _get(resultado.json, "valor")
            return AliquotaMunicipal(encontrado=True, aliquota=str(aliquota) if aliquota else None)
        if status in (400, 404):
            mensagens = extrair_mensagens(resultado.json)
            texto = "; ".join(m.texto() for m in mensagens) or None
            return AliquotaMunicipal(encontrado=False if status == 404 else None, mensagem=texto)
        return AliquotaMunicipal(encontrado=None, mensagem=f"HTTP {status}")


# ---------------------------------------------------------------------------
# Dublê para teste e desenvolvimento offline
# ---------------------------------------------------------------------------
class SefinMockAdapter:
    """Dublê determinístico: emite, consulta e cancela sem tocar a rede.

    Não substitui teste de homologação. Existe para exercitar o fluxo completo
    (inclusive erro) sem certificado, e para a suíte rodar em CI.
    """

    def __init__(
        self,
        ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO,
        *,
        xml_nfse: bytes | None = None,
        falhar_emissao: ErroSefin | None = None,
        falhar_timeout: bool = False,
        representacao: tuple[str, str] | None = None,
    ) -> None:
        self.ambiente = ambiente
        #: `(indRepresentacao, CNPJ/CPF)` que o dublê põe em `emitRepres` na NFS-e 1.02 (NT 009 v1.02 item 2.18),
        #: como a SEFIN faz quando a nota é emitida por representante.
        self.representacao = representacao
        #: Quando None, a NFS-e é derivada da DPS recebida em `emitir` — um dublê
        #: que devolve XML fixo faz o DANFSe parecer quebrado e esconde erro real
        #: de extração.
        self.xml_nfse = xml_nfse
        self.falhar_emissao = falhar_emissao
        self.falhar_timeout = falhar_timeout
        self.chamadas: list[tuple[str, Any]] = []
        self._emitidas: dict[str, RespostaEmissao] = {}
        self._por_dps: dict[str, str] = {}
        self._eventos: dict[tuple[str, str, int], bytes] = {}
        #: Notas que o dublê já cancelou por substituição (o 105102 que a SEFIN registra sozinha).
        self._substituidas: set[str] = set()

    def fechar(self) -> None:
        return None

    def __enter__(self) -> SefinMockAdapter:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def emitir(self, dps_assinada: bytes) -> RespostaEmissao:
        self.chamadas.append(("emitir", dps_assinada))
        if self.falhar_emissao is not None:
            raise self.falhar_emissao
        if self.falhar_timeout:
            raise ErroSefin(
                TipoErroFiscal.AMBIGUO,
                "a conexão caiu antes da resposta — o documento pode ter sido gerado",
            )

        id_dps = _extrair_id_dps(dps_assinada)
        versao = _versao_para_o_duble(dps_assinada)
        chave = _chave_simulada(id_dps, versao, ano_mes_da_dps(dps_assinada))
        substituida = _substituicao_da_dps(dps_assinada)
        if substituida is not None and substituida[0] in self._substituidas:
            # E0046 do Anexo I: nota cancelada (inclusive por substituição) não pode ser substituída.
            raise ErroSefin(
                TipoErroFiscal.REJEICAO,
                "a SEFIN recusou a DPS",
                [MensagemSefin("E0046", "Uma NFS-e cancelada não pode ser substituída.")],
            )
        # Se o XML da NFS-e não foi fixado explicitamente, deriva da DPS recebida:
        # um dublê que devolve XML vazio faz o DANFSe parecer quebrado e esconde
        # erro real de extração.
        xml_nfse = self.xml_nfse or _nfse_de_dps(
            dps_assinada,
            chave,
            versao,
            self.representacao if versao is VersaoLeiaute.V1_02 else None,
        )
        resposta = RespostaEmissao(
            chave_acesso=chave,
            nfse_xml=xml_nfse,
            id_dps=id_dps,
            data_processamento="2026-11-25T12:00:00-03:00",
            # O dublê imita o contrato real: `cStat=100` é o que a SEFIN devolve ao autorizar.
            codigo_status=_extrair_cstat(xml_nfse),
        )
        self._emitidas[chave] = resposta
        if id_dps:
            self._por_dps[id_dps] = chave
        if substituida is not None:
            # Como o Sistema Nacional: a substituta nasce e, no mesmo processamento, a substituída ganha o 105102,
            # com cMotivo/xMotivo da DPS e a chave da substituta (Anexo II v1.02).
            antiga, c_motivo, x_motivo = substituida
            self._substituidas.add(antiga)
            self._eventos[(antiga, "105102", 1)] = _evento_105102(
                antiga, chave, c_motivo, x_motivo, versao, dps_assinada, tp_amb(self.ambiente)
            )
        return resposta

    def consultar_dps(self, id_dps: str) -> str | None:
        self.chamadas.append(("consultar_dps", id_dps))
        return self._por_dps.get(id_dps)

    def consultar_nfse(self, chave: str) -> RespostaEmissao:
        self.chamadas.append(("consultar_nfse", chave))
        if chave not in self._emitidas:
            raise ErroSefin(
                TipoErroFiscal.REJEICAO,
                "NFS-e não encontrada",
                [MensagemSefin("E0001", "não encontrada")],
            )
        return self._emitidas[chave]

    def registrar_evento(
        self, chave: str, pedido_assinado: bytes, *, operacao: str = "o evento"
    ) -> RespostaEvento:
        # `operacao` existe no Protocol (usada nas mensagens de erro do cliente real).
        # O dublê precisa aceitar o mesmo contrato, senão os testes passam com uma
        # interface e a produção usa outra.
        self.chamadas.append(("registrar_evento", (chave, pedido_assinado)))
        # O evento registrado sai na versão do pedido, como a SEFIN do endpoint daquela versão faria.
        versao = _versao_para_o_duble(pedido_assinado)
        codigo, pedido, assinatura = _pedido_para_o_duble(
            chave, pedido_assinado, versao, tp_amb(self.ambiente)
        )
        sequencia = 1 + sum(item[:2] == (chave, codigo) for item in self._eventos)
        xml = _evento_registrado(chave, codigo, sequencia, versao, pedido, assinatura)
        self._eventos[(chave, codigo, sequencia)] = xml
        return RespostaEvento(evento_xml=xml, data_processamento=DH_EVENTO_DO_DUBLE)

    def consultar_evento(self, chave: str, tipo: str, n_seq: int = 1) -> bytes | None:
        self.chamadas.append(("consultar_evento", (chave, tipo, n_seq)))
        return self._eventos.get((chave, tipo, n_seq))

    def distribuicao_dfe(self, nsu: int, *, cnpj_consulta: str | None = None) -> LoteDistribuicao:
        self.chamadas.append(("distribuicao_dfe", nsu))
        documentos = [
            DocumentoDistribuido(
                nsu=nsu,
                chave_acesso=chave,
                tipo_documento="NFSE",
                tipo_evento=None,
                xml=resposta.nfse_xml,
                data_geracao=resposta.data_processamento,
            )
            for chave, resposta in self._emitidas.items()
        ]
        status = "DOCUMENTOS_LOCALIZADOS" if documentos else "NENHUM_DOCUMENTO_LOCALIZADO"
        return LoteDistribuicao(status=status, documentos=documentos)

    def danfse(self, chave: str) -> bytes | None:
        """O dublê do ADN ``GET /danfse/{chave}``: um PDF marcado como do dublê, só para a nota que ele emitiu."""
        self.chamadas.append(("danfse", chave))
        if chave not in self._emitidas:
            return None
        return PDF_DANFSE_DO_DUBLE + chave.encode("ascii") + b"\n%%EOF\n"

    def eventos_nfse(self, chave: str) -> LoteDistribuicao:
        self.chamadas.append(("eventos_nfse", chave))
        documentos = [
            DocumentoDistribuido(
                nsu=1,
                chave_acesso=chave,
                tipo_documento="EVENTO",
                tipo_evento=tipo,
                xml=xml,
                data_geracao=None,
            )
            for (chave_evento, tipo, _seq), xml in self._eventos.items()
            if chave_evento == chave
        ]
        status = "DOCUMENTOS_LOCALIZADOS" if documentos else "NENHUM_DOCUMENTO_LOCALIZADO"
        return LoteDistribuicao(status=status, documentos=documentos)


def _substituicao_da_dps(dps: bytes) -> tuple[str, str, str | None] | None:
    """`(chSubstda, cMotivo, xMotivo)` do grupo `subst` da DPS, ou `None` sem ele (ou com XML ilegível)."""
    from notasbr.erros import XmlInvalido
    from notasbr.xml_util import navegar, parse_seguro, texto_em

    try:
        grupo = navegar(parse_seguro(dps), "infDPS/subst")
    except XmlInvalido:
        return None
    chave = texto_em(grupo, "chSubstda")
    if not chave:
        return None
    return chave, texto_em(grupo, "cMotivo") or "", texto_em(grupo, "xMotivo")


DH_EVENTO_DO_DUBLE = "2026-11-25T12:01:00-03:00"
#: Início do "PDF" que o dublê devolve em `danfse`: identifica no teste que a página veio do ADN dublado.
PDF_DANFSE_DO_DUBLE = b"%PDF-1.4\n% DANFSe do duble do ADN para "


def _evento_registrado(
    chave: str,
    codigo: str,
    sequencia: int,
    versao: VersaoLeiaute,
    pedido: str,
    assinatura: str = "",
) -> bytes:
    """O `evento` do XSD (`TCEvento`, `evento_v1.01.xsd` e `evento_v1.02.xsd`) em volta do `pedRegEvento`."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<evento xmlns="{NS_NFSE_MOCK}" versao="{versao.value}">'
        f'<infEvento Id="EVT{chave}{codigo}{sequencia:03d}"><verAplic>duble</verAplic><ambGer>2</ambGer>'
        f"<nSeqEvento>{sequencia:03d}</nSeqEvento><dhProc>{DH_EVENTO_DO_DUBLE}</dhProc><nDFSe>1</nDFSe>"
        f"{pedido}</infEvento>{assinatura}</evento>"
    ).encode()


def _pedido_para_o_duble(
    chave: str, pedido_assinado: bytes, versao: VersaoLeiaute, ambiente: str
) -> tuple[str, str, str]:
    """`(código, pedRegEvento, Signature)` do pedido recebido. A assinatura dele ocupa o lugar da do Sistema Nacional.

    Pedido ilegível ou sem grupo de evento (testes de erro) vira um cancelamento mínimo: o dublê não recusa.
    """
    from lxml import etree

    from app.core.xml_seguro import XmlComDtd, ler_xml_externo

    minimo = (
        "101101",
        f'<pedRegEvento versao="{versao.value}"><infPedReg Id="PRE{chave}101101"><tpAmb>{ambiente}</tpAmb>'
        f"<chNFSe>{chave}</chNFSe><e101101/></infPedReg></pedRegEvento>",
        "",
    )
    try:
        raiz = ler_xml_externo(pedido_assinado)
    except (etree.XMLSyntaxError, XmlComDtd):
        return minimo
    grupos = [etree.QName(no).localname for no in raiz.iterfind("{*}infPedReg/*")]
    codigo = next((nome[1:] for nome in grupos if re.fullmatch(r"e[0-9]{6}", nome)), None)
    if codigo is None:
        return minimo
    assinaturas = [
        etree.tostring(no, encoding="unicode", with_tail=False)
        for no in raiz.iterfind("{*}Signature")
    ]
    return codigo, etree.tostring(raiz, encoding="unicode"), "".join(assinaturas)


def _evento_105102(
    antiga: str,
    substituta: str,
    c_motivo: str,
    x_motivo: str | None,
    versao: VersaoLeiaute,
    dps: bytes,
    ambiente: str,
) -> bytes:
    """Evento de cancelamento por substituição como o dublê o devolve na consulta de eventos da nota antiga.

    Ambiente e autor são os da DPS (sem `tpAmb` nela, o do dublê). Sem `Signature`: não há pedido assinado de onde copiá-la.
    """
    from notasbr.xml_util import navegar, parse_seguro, texto_em

    inf = navegar(parse_seguro(dps), "infDPS")
    da_nota = texto_em(inf, "tpAmb") or ambiente
    quem = GRUPO_DO_EMITENTE.get(texto_em(inf, "tpEmit") or "1", "prest")
    autor = texto_em(inf, f"{quem}/CNPJ") or "0" * 14
    descricao = f"<xMotivo>{escape(x_motivo)}</xMotivo>" if x_motivo else ""
    return _evento_registrado(
        antiga,
        "105102",
        1,
        versao,
        f'<pedRegEvento versao="{versao.value}"><infPedReg Id="PRE{antiga}105102"><tpAmb>{da_nota}</tpAmb>'
        f"<verAplic>duble</verAplic><dhEvento>{DH_EVENTO_DO_DUBLE}</dhEvento><CNPJAutor>{autor}</CNPJAutor>"
        f"<chNFSe>{antiga}</chNFSe><e105102><xDesc>Cancelamento de NFS-e por Substituição</xDesc>"
        f"<cMotivo>{c_motivo}</cMotivo>{descricao}<chSubstituta>{substituta}</chSubstituta>"
        "</e105102></infPedReg></pedRegEvento>",
    )


def _versao_para_o_duble(xml: bytes) -> VersaoLeiaute:
    """O dublê aceita qualquer coisa (inclusive XML quebrado, para exercitar erro): sem versão legível, 1.01."""
    try:
        return versao_do_xml(xml)
    except ValueError:
        return VersaoLeiaute.V1_01


def _extrair_id_dps(dps: bytes) -> str | None:
    """Lê o atributo `Id` de `infDPS` sem depender de namespace."""
    from notasbr.erros import XmlInvalido
    from notasbr.xml_util import local, parse_seguro

    try:
        raiz = parse_seguro(dps)
    except XmlInvalido:
        return None
    for elemento in raiz.iter():
        if local(elemento.tag) == "infDPS":
            return elemento.get("Id")
        if local(elemento.tag) == "infDps":
            return elemento.get("Id")
    return None
