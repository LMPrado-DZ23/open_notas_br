"""Montagem das mensagens ABRASF 2.04 a partir do modelo tipado.

Ordem e nome de cada elemento seguem as `xsd:sequence` do XSD oficial; o resultado de cada função
pública é validado contra a errata antes de sair daqui, então XML fora do leiaute não chega ao
transporte.

Formato de dado (manual 2.04, item 8.1): data `AAAA-MM-DD`; decimal com ponto e sem separador de
milhar; sem zero não significativo; tag de valor nulo **omitida** (não vazia).

O RPS e o pedido de cancelamento são montados como **elementos isolados com o namespace declarado**
(`<Rps xmlns="http://www.abrasf.org.br/nfse.xsd">`), porque o manual (7.3.3, Observação) manda assinar
cada RPS isoladamente, identificando o namespace, antes de agrupá-los no lote.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal

from lxml import etree

from app.nfse.abrasf204.esquema import NS_NFSE, VERSAO_LEIAUTE, ErroLeiauteAbrasf, validar
from app.nfse.abrasf204.modelo import (
    Contato,
    CpfCnpj,
    Endereco,
    IdentificacaoPessoa,
    IdentificacaoRps,
    Lote,
    PedidoCancelamento,
    Rps,
    Servico,
    Tomador,
    Valores,
)

_CENTAVO = Decimal("0.01")


def _q(nome: str) -> str:
    return f"{{{NS_NFSE}}}{nome}"


def _filho(pai: etree._Element, nome: str, texto: str | None = None) -> etree._Element:
    elemento = etree.SubElement(pai, _q(nome))
    if texto is not None:
        elemento.text = texto
    return elemento


def _opcional(pai: etree._Element, nome: str, texto: str | None) -> None:
    """Tag de valor nulo é omitida (manual 8.1), nunca enviada vazia."""
    if texto is not None:
        _filho(pai, nome, texto)


def _sim_nao(valor: bool) -> str:
    """`tsSimNao`: 1 Sim; 2 Não."""
    return "1" if valor else "2"


def _data(valor: date) -> str:
    # `datetime` é subclasse de `date`; aceitá-lo aqui truncaria a hora em silêncio.
    if isinstance(valor, datetime) or not isinstance(valor, date):
        raise ErroLeiauteAbrasf(f"campo xsd:date exige date, recebido {type(valor).__name__}")
    return valor.isoformat()


def _decimal(valor: Decimal, *, campo: str) -> str:
    """Decimal com no máximo duas casas (`tsValor`/`tsAliquota`: fractionDigits 2).

    Valor com mais casas é **recusado**, não arredondado: arredondar dinheiro em silêncio muda o
    documento fiscal sem ninguém pedir.
    """
    if not isinstance(valor, Decimal):
        raise ErroLeiauteAbrasf(f"{campo} exige Decimal, recebido {type(valor).__name__}")
    if not valor.is_finite() or valor != valor.quantize(_CENTAVO):
        raise ErroLeiauteAbrasf(f"{campo} com mais de duas casas decimais: {valor}")
    return format(valor.quantize(_CENTAVO), "f")


def _cpf_cnpj(pai: etree._Element, valor: CpfCnpj) -> None:
    if (valor.cnpj is None) == (valor.cpf is None):
        raise ErroLeiauteAbrasf("CpfCnpj exige exatamente um entre CNPJ e CPF")
    grupo = _filho(pai, "CpfCnpj")
    if valor.cnpj is not None:
        _filho(grupo, "Cnpj", valor.cnpj)
    else:
        _filho(grupo, "Cpf", valor.cpf)


def _pessoa(pai: etree._Element, nome: str, pessoa: IdentificacaoPessoa) -> None:
    grupo = _filho(pai, nome)
    _cpf_cnpj(grupo, pessoa.cpf_cnpj)
    _opcional(grupo, "InscricaoMunicipal", pessoa.inscricao_municipal)


def _identificacao_rps(pai: etree._Element, nome: str, ident: IdentificacaoRps) -> None:
    grupo = _filho(pai, nome)
    _filho(grupo, "Numero", str(ident.numero))
    _filho(grupo, "Serie", ident.serie)
    _filho(grupo, "Tipo", str(int(ident.tipo)))


def _endereco(pai: etree._Element, endereco: Endereco) -> None:
    grupo = _filho(pai, "Endereco")
    _filho(grupo, "Endereco", endereco.endereco)
    _filho(grupo, "Numero", endereco.numero)
    _opcional(grupo, "Complemento", endereco.complemento)
    _filho(grupo, "Bairro", endereco.bairro)
    _filho(grupo, "CodigoMunicipio", endereco.codigo_municipio)
    _filho(grupo, "Uf", endereco.uf)
    _filho(grupo, "Cep", endereco.cep)


def _contato(pai: etree._Element, contato: Contato) -> None:
    grupo = _filho(pai, "Contato")
    _opcional(grupo, "Telefone", contato.telefone)
    _opcional(grupo, "Email", contato.email)


def _tomador(pai: etree._Element, tomador: Tomador) -> None:
    grupo = _filho(pai, "TomadorServico")
    if tomador.identificacao is not None:
        _pessoa(grupo, "IdentificacaoTomador", tomador.identificacao)
    _opcional(grupo, "NifTomador", tomador.nif)
    _filho(grupo, "RazaoSocial", tomador.razao_social)
    if tomador.endereco is not None:
        _endereco(grupo, tomador.endereco)
    if tomador.contato is not None:
        _contato(grupo, tomador.contato)


#: Ordem da `xsd:sequence` de `tcValoresDeclaracaoServico`, campo do modelo -> elemento.
_ORDEM_VALORES: tuple[tuple[str, str], ...] = (
    ("valor_servicos", "ValorServicos"),
    ("valor_deducoes", "ValorDeducoes"),
    ("valor_pis", "ValorPis"),
    ("valor_cofins", "ValorCofins"),
    ("valor_inss", "ValorInss"),
    ("valor_ir", "ValorIr"),
    ("valor_csll", "ValorCsll"),
    ("outras_retencoes", "OutrasRetencoes"),
    ("val_tot_tributos", "ValTotTributos"),
    ("valor_iss", "ValorIss"),
    ("aliquota", "Aliquota"),
    ("desconto_incondicionado", "DescontoIncondicionado"),
    ("desconto_condicionado", "DescontoCondicionado"),
)


def _valores(pai: etree._Element, valores: Valores) -> None:
    grupo = _filho(pai, "Valores")
    for atributo, elemento in _ORDEM_VALORES:
        valor = getattr(valores, atributo)
        if valor is not None:
            _filho(grupo, elemento, _decimal(valor, campo=elemento))


def _servico(pai: etree._Element, servico: Servico) -> None:
    grupo = _filho(pai, "Servico")
    _valores(grupo, servico.valores)
    _filho(grupo, "IssRetido", _sim_nao(servico.iss_retido))
    if servico.responsavel_retencao is not None:
        _filho(grupo, "ResponsavelRetencao", str(int(servico.responsavel_retencao)))
    _filho(grupo, "ItemListaServico", servico.item_lista_servico)
    _opcional(grupo, "CodigoCnae", servico.codigo_cnae)
    _opcional(grupo, "CodigoTributacaoMunicipio", servico.codigo_tributacao_municipio)
    _opcional(grupo, "CodigoNbs", servico.codigo_nbs)
    _filho(grupo, "Discriminacao", servico.discriminacao)
    _filho(grupo, "CodigoMunicipio", servico.codigo_municipio)
    _opcional(grupo, "CodigoPais", servico.codigo_pais)
    _filho(grupo, "ExigibilidadeISS", str(int(servico.exigibilidade_iss)))
    _opcional(grupo, "IdentifNaoExigibilidade", servico.identif_nao_exigibilidade)
    _opcional(grupo, "MunicipioIncidencia", servico.municipio_incidencia)
    _opcional(grupo, "NumeroProcesso", servico.numero_processo)


def montar_rps(rps: Rps) -> etree._Element:
    """`Rps` (`tcDeclaracaoPrestacaoServico`) isolado, com namespace, ainda sem assinatura."""
    raiz = etree.Element(_q("Rps"), nsmap={None: NS_NFSE})
    inf = _filho(raiz, "InfDeclaracaoPrestacaoServico")
    inf.set("Id", rps.id_declaracao)

    grupo_rps = _filho(inf, "Rps")
    _identificacao_rps(grupo_rps, "IdentificacaoRps", rps.identificacao)
    _filho(grupo_rps, "DataEmissao", _data(rps.data_emissao))
    _filho(grupo_rps, "Status", str(int(rps.status)))

    _filho(inf, "Competencia", _data(rps.competencia))
    _servico(inf, rps.servico)
    _pessoa(inf, "Prestador", rps.prestador)
    if rps.tomador is not None:
        _tomador(inf, rps.tomador)
    if rps.regime_especial_tributacao is not None:
        _filho(inf, "RegimeEspecialTributacao", str(int(rps.regime_especial_tributacao)))
    _filho(inf, "OptanteSimplesNacional", _sim_nao(rps.optante_simples_nacional))
    _filho(inf, "IncentivoFiscal", _sim_nao(rps.incentivo_fiscal))
    _opcional(inf, "InformacoesComplementares", rps.informacoes_complementares)
    return raiz


def montar_pedido_cancelamento(pedido: PedidoCancelamento) -> etree._Element:
    """`Pedido` (`tcPedidoCancelamento`) isolado, com namespace, ainda sem assinatura."""
    raiz = etree.Element(_q("Pedido"), nsmap={None: NS_NFSE})
    inf = _filho(raiz, "InfPedidoCancelamento")
    inf.set("Id", pedido.id_pedido)
    ident = _filho(inf, "IdentificacaoNfse")
    _filho(ident, "Numero", str(pedido.numero_nfse))
    _cpf_cnpj(ident, pedido.cpf_cnpj)
    _opcional(ident, "InscricaoMunicipal", pedido.inscricao_municipal)
    _filho(ident, "CodigoMunicipio", pedido.codigo_municipio)
    _filho(inf, "CodigoCancelamento", str(int(pedido.codigo_cancelamento)))
    return raiz


def _envio(nome: str, filhos: Iterable[etree._Element]) -> etree._Element:
    raiz = etree.Element(_q(nome), nsmap={None: NS_NFSE})
    for filho in filhos:
        raiz.append(filho)
    return raiz


def montar_gerar_nfse(rps: etree._Element) -> etree._Element:
    """`GerarNfseEnvio` com o `Rps` (assinado ou não) já montado."""
    envio = _envio("GerarNfseEnvio", [rps])
    validar(envio, elemento="GerarNfseEnvio")
    return envio


def montar_lote(lote: Lote, rps: Iterable[etree._Element], *, sincrono: bool) -> etree._Element:
    """`EnviarLoteRpsSincronoEnvio` ou `EnviarLoteRpsEnvio`, ainda sem a assinatura do lote.

    `QuantidadeRps` é calculada dos RPS recebidos, não informada: um número divergente da lista é
    erro que o próprio montador pode evitar.
    """
    lista = list(rps)
    nome = "EnviarLoteRpsSincronoEnvio" if sincrono else "EnviarLoteRpsEnvio"
    envio = etree.Element(_q(nome), nsmap={None: NS_NFSE})
    grupo = _filho(envio, "LoteRps")
    grupo.set("Id", lote.id_lote)
    grupo.set("versao", VERSAO_LEIAUTE)
    _filho(grupo, "NumeroLote", str(lote.numero_lote))
    _pessoa(grupo, "Prestador", lote.prestador)
    _filho(grupo, "QuantidadeRps", str(len(lista)))
    lista_rps = _filho(grupo, "ListaRps")
    for elemento in lista:
        lista_rps.append(elemento)
    return envio


def validar_lote(envio: etree._Element) -> etree._Element:
    """Valida o lote depois da assinatura (ou sem ela, quando o município não assina o lote)."""
    validar(envio, elemento=etree.QName(envio).localname)
    return envio


def montar_consulta_rps(
    identificacao: IdentificacaoRps, prestador: IdentificacaoPessoa
) -> etree._Element:
    """`ConsultarNfseRpsEnvio` (serviço ConsultarNfsePorRps)."""
    envio = etree.Element(_q("ConsultarNfseRpsEnvio"), nsmap={None: NS_NFSE})
    _identificacao_rps(envio, "IdentificacaoRps", identificacao)
    _pessoa(envio, "Prestador", prestador)
    validar(envio, elemento="ConsultarNfseRpsEnvio")
    return envio


def montar_consulta_lote(protocolo: str, prestador: IdentificacaoPessoa) -> etree._Element:
    """`ConsultarLoteRpsEnvio` (serviço ConsultarLoteRps)."""
    envio = etree.Element(_q("ConsultarLoteRpsEnvio"), nsmap={None: NS_NFSE})
    _pessoa(envio, "Prestador", prestador)
    _filho(envio, "Protocolo", protocolo)
    validar(envio, elemento="ConsultarLoteRpsEnvio")
    return envio


def montar_cancelar(pedido: etree._Element) -> etree._Element:
    """`CancelarNfseEnvio` com o `Pedido` (assinado ou não) já montado."""
    envio = _envio("CancelarNfseEnvio", [pedido])
    validar(envio, elemento="CancelarNfseEnvio")
    return envio


def montar_cabecalho() -> etree._Element:
    """Área de cabeçalho (manual 7.4.1): versão do leiaute da área de dados."""
    cabecalho = etree.Element(_q("cabecalho"), nsmap={None: NS_NFSE})
    cabecalho.set("versao", VERSAO_LEIAUTE)
    _filho(cabecalho, "versaoDados", VERSAO_LEIAUTE)
    validar(cabecalho, elemento="cabecalho")
    return cabecalho


def serializar(elemento: etree._Element) -> bytes:
    """UTF-8 (manual 7.4), sem espaço nem quebra entre tags (manual 8.1)."""
    return etree.tostring(elemento, encoding="UTF-8", xml_declaration=False)
