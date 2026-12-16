"""Apoio dos testes ABRASF 2.04: entrada de exemplo, retornos sintéticos e transporte falso.

Município **fictício** (`9999901`, URL `.test`): nenhum teste fala com prefeitura. Os retornos são
sintéticos, mas montados no leiaute oficial — cada um é validado contra a errata do XSD pelo próprio
driver, então um retorno fora do schema faria o teste falhar.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.nfse.abrasf204.esquema import NS_NFSE
from app.nfse.abrasf204.modelo import (
    CodigoCancelamento,
    Contato,
    CpfCnpj,
    Endereco,
    ExigibilidadeIss,
    IdentificacaoPessoa,
    IdentificacaoRps,
    Lote,
    PedidoCancelamento,
    Rps,
    Servico,
    Tomador,
    Valores,
)
from app.nfse.abrasf204.montagem import montar_rps, serializar
from app.nfse.abrasf204.soap import NS_SOAP11, NS_WS, Operacao
from lxml import etree

IBGE_FICTICIO = "9999901"
URL_FICTICIA = "https://nfse.municipio-ficticio.test/ws"
FONTE_FICTICIA = "https://municipio-ficticio.test/manual-abrasf-2.04"
CNPJ_PRESTADOR = "11222333000181"


def prestador() -> IdentificacaoPessoa:
    return IdentificacaoPessoa(CpfCnpj(cnpj=CNPJ_PRESTADOR), inscricao_municipal="12345")


def rps_exemplo(numero: int = 1, *, id_declaracao: str | None = None) -> Rps:
    return Rps(
        id_declaracao=id_declaracao or f"rps{numero}",
        identificacao=IdentificacaoRps(numero=numero, serie="A1"),
        data_emissao=date(2026, 12, 10),
        competencia=date(2026, 12, 1),
        servico=Servico(
            valores=Valores(
                valor_servicos=Decimal("1500.00"),
                valor_iss=Decimal("75.00"),
                aliquota=Decimal("5.00"),
            ),
            iss_retido=False,
            item_lista_servico="01.07",
            discriminacao="Suporte técnico em informática",
            codigo_municipio=IBGE_FICTICIO,
            exigibilidade_iss=ExigibilidadeIss.EXIGIVEL,
            municipio_incidencia=IBGE_FICTICIO,
        ),
        prestador=prestador(),
        tomador=Tomador(
            razao_social="Cliente Fictício Ltda",
            identificacao=IdentificacaoPessoa(CpfCnpj(cpf="12345678909")),
            endereco=Endereco(
                endereco="Rua das Flores",
                numero="10",
                bairro="Centro",
                codigo_municipio=IBGE_FICTICIO,
                uf="GO",
                cep="74000000",
                complemento="Sala 2",
            ),
            contato=Contato(email="cliente@example.com"),
        ),
        optante_simples_nacional=False,
        incentivo_fiscal=False,
    )


def lote_exemplo(quantidade: int = 2) -> Lote:
    return Lote(
        id_lote="lote7",
        numero_lote=7,
        prestador=prestador(),
        rps=tuple(rps_exemplo(n) for n in range(1, quantidade + 1)),
    )


def pedido_exemplo() -> PedidoCancelamento:
    return PedidoCancelamento(
        id_pedido="canc1",
        numero_nfse=2026000001,
        cpf_cnpj=CpfCnpj(cnpj=CNPJ_PRESTADOR),
        inscricao_municipal="12345",
        codigo_municipio=IBGE_FICTICIO,
        codigo_cancelamento=CodigoCancelamento.ERRO_NA_EMISSAO,
    )


# ---------------------------------------------------------------------------------------------
# Retornos sintéticos no leiaute oficial
# ---------------------------------------------------------------------------------------------
def comp_nfse(numero: str = "2026000001", *, rps: int = 1, cancelada: bool = False) -> str:
    """`CompNfse` completo (`tcCompNfse`), com a declaração do RPS de exemplo."""
    declaracao = montar_rps(rps_exemplo(rps))
    declaracao.tag = f"{{{NS_NFSE}}}DeclaracaoPrestacaoServico"
    decl = serializar(declaracao).decode().replace(f' xmlns="{NS_NFSE}"', "")
    cancelamento = (
        '<NfseCancelamento versao="2.04"><Confirmacao><Pedido><InfPedidoCancelamento>'
        f"<IdentificacaoNfse><Numero>{numero}</Numero><CpfCnpj><Cnpj>{CNPJ_PRESTADOR}</Cnpj></CpfCnpj>"
        f"<CodigoMunicipio>{IBGE_FICTICIO}</CodigoMunicipio></IdentificacaoNfse>"
        "<CodigoCancelamento>1</CodigoCancelamento></InfPedidoCancelamento></Pedido>"
        "<DataHora>2026-12-10T15:00:00</DataHora></Confirmacao></NfseCancelamento>"
        if cancelada
        else ""
    )
    return (
        f'<CompNfse><Nfse versao="2.04"><InfNfse Id="nfse{numero}"><Numero>{numero}</Numero>'
        "<CodigoVerificacao>AB12CD34</CodigoVerificacao><DataEmissao>2026-12-10T14:30:00</DataEmissao>"
        "<ValoresNfse><BaseCalculo>1500.00</BaseCalculo><Aliquota>5.00</Aliquota>"
        "<ValorIss>75.00</ValorIss><ValorLiquidoNfse>1500.00</ValorLiquidoNfse></ValoresNfse>"
        "<PrestadorServico><RazaoSocial>Prestador Fictício SA</RazaoSocial><Endereco>"
        "<Endereco>Av. Central</Endereco><Numero>100</Numero><Bairro>Centro</Bairro>"
        f"<CodigoMunicipio>{IBGE_FICTICIO}</CodigoMunicipio><Uf>GO</Uf><Cep>74000000</Cep>"
        "</Endereco></PrestadorServico>"
        f"<OrgaoGerador><CodigoMunicipio>{IBGE_FICTICIO}</CodigoMunicipio><Uf>GO</Uf></OrgaoGerador>"
        f"{decl}</InfNfse></Nfse>{cancelamento}</CompNfse>"
    )


def lista_erros(*codigos: str, correcao: bool = True) -> str:
    itens = "".join(
        f"<MensagemRetorno><Codigo>{c}</Codigo><Mensagem>Mensagem do código {c}</Mensagem>"
        + ("<Correcao>Corrija o campo.</Correcao>" if correcao else "")
        + "</MensagemRetorno>"
        for c in codigos
    )
    return f"<ListaMensagemRetorno>{itens}</ListaMensagemRetorno>"


def lista_alertas(*codigos: str) -> str:
    itens = "".join(
        f"<MensagemRetorno><Codigo>{c}</Codigo><Mensagem>Alerta {c}</Mensagem></MensagemRetorno>"
        for c in codigos
    )
    return f"<ListaMensagemAlertaRetorno>{itens}</ListaMensagemAlertaRetorno>"


def lista_erros_lote(*pares: tuple[int, str]) -> str:
    itens = "".join(
        f"<MensagemRetorno><IdentificacaoRps><Numero>{n}</Numero><Serie>A1</Serie><Tipo>1</Tipo>"
        f"</IdentificacaoRps><Codigo>{c}</Codigo><Mensagem>Erro {c} no RPS {n}</Mensagem>"
        "</MensagemRetorno>"
        for n, c in pares
    )
    return f"<ListaMensagemRetornoLote>{itens}</ListaMensagemRetornoLote>"


def retorno_substituicao(
    *,
    substituida: str = "2026000001",
    rps_substituida: int = 1,
    substituidora: str = "2026000002",
    rps_substituta: int = 2,
    alerta: str = "",
) -> str:
    """`SubstituirNfseResposta`: a nota cancelada (`NfseSubstituida`) e a nova (`NfseSubstituidora`)."""
    cancelada = comp_nfse(substituida, rps=rps_substituida, cancelada=True)
    nova = comp_nfse(substituidora, rps=rps_substituta)
    return resposta(
        "SubstituirNfseResposta",
        "<RetSubstituicao>"
        f"<NfseSubstituida>{cancelada}{alerta}</NfseSubstituida>"
        f"<NfseSubstituidora>{nova}</NfseSubstituidora></RetSubstituicao>",
    )


def lista_servicos(elemento: str, *rps: int, pagina: int = 1) -> str:
    """Resposta de consulta por filtro: uma NFS-e por RPS, com `Pagina` (`ListaNfse`)."""
    notas = "".join(comp_nfse(f"20260000{n:02d}", rps=n) for n in rps)
    return resposta(elemento, f"<ListaNfse>{notas}<Pagina>{pagina}</Pagina></ListaNfse>")


def resposta(elemento: str, conteudo: str) -> str:
    return f'<{elemento} xmlns="{NS_NFSE}">{conteudo}</{elemento}>'


def envelope_soap(operacao: Operacao, xml_retorno: str, *, declaracao: str = "") -> bytes:
    """Envelope SOAP 1.1 com `outputXML` como texto (WSDL: `xsd:string`)."""
    envelope = etree.Element(f"{{{NS_SOAP11}}}Envelope", nsmap={"soap": NS_SOAP11})
    corpo = etree.SubElement(envelope, f"{{{NS_SOAP11}}}Body")
    saida = etree.SubElement(corpo, f"{{{NS_WS}}}{operacao.value}Response")
    etree.SubElement(saida, "outputXML").text = declaracao + xml_retorno
    return etree.tostring(envelope, encoding="UTF-8", xml_declaration=True)


class TransporteFalso:
    """Registra cada envio e devolve a resposta programada (bytes) ou levanta a exceção programada."""

    def __init__(self, resposta: bytes | Exception) -> None:
        self._resposta = resposta
        self.envios: list[dict[str, object]] = []

    async def enviar(self, *, url, corpo, acao_soap, versao_soap, credencial) -> bytes:
        self.envios.append(
            {
                "url": url,
                "corpo": corpo,
                "acao_soap": acao_soap,
                "versao_soap": versao_soap,
                "credencial": credencial,
            }
        )
        if isinstance(self._resposta, Exception):
            raise self._resposta
        return self._resposta


def dados_enviados(
    envio: dict[str, object], operacao: Operacao
) -> tuple[etree._Element, etree._Element]:
    """Extrai (cabecalho, dados) do envelope enviado, como o provedor faria."""
    envelope = etree.fromstring(envio["corpo"])
    pedido = envelope.find(f".//{{{NS_WS}}}{operacao.value}Request")
    cabecalho = etree.fromstring(pedido.findtext("nfseCabecMsg").encode())
    dados = etree.fromstring(pedido.findtext("nfseDadosMsg").encode())
    return cabecalho, dados
