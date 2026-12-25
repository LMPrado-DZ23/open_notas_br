"""NFS-e pela rota municipal ABRASF 2.04: emissão, consulta (reconciliação) e cancelamento.

Entra quando `decidir_rota` diz **municipal** (município não aderente ao Emissor Nacional, parâmetro
confirmado, contribuinte fora da obrigação nacional). Quem atende é o registro `municipios_nfse`
(`app/nfse/abrasf204/roteamento.py`): sem registro utilizável a emissão falha com código estável
(`NFSE_MUNICIPIO_SEM_REGISTRO` e vizinhos) — nunca cai no nacional nem no dublê `NFSE_ADAPTER=mock`.

As garantias são as do caminho nacional (`app/nfse/servico.py`), na mesma ordem:

1. **Idempotência** e **configuração fiscal** ficam no `servico.emitir`, antes de chegar aqui.
2. **Recusa antes do certificado e do número**: o registro do município é resolvido primeiro.
3. **Número do RPS monotônico**: o mesmo contador da DPS (`proximo_numero_dps` da configuração fiscal do
   município e ambiente), com incremento no banco.
4. **Desfecho ambíguo não vira erro**: falha de transporte, retorno ilegível ou retorno que não
   corresponde ao pedido levam a `ConsultarNfsePorRps` antes de qualquer conclusão. Sem nota encontrada,
   a fatura fica em `PROCESSANDO` com o evento `timeout_ambiguo` (com o RPS), que a reconciliação usa.
   Fatura, número e RPS assinado são confirmados no banco **antes** do envio (`app/nfse/tentativa.py`).
5. **Recusa do município** (`ListaMensagemRetorno`) vira `ErroSefin(REJEICAO)` com os códigos do
   município: a rota responde 502 e a fatura fica `REJEITADA`, como no nacional.

Identificação do documento: a NFS-e municipal **não tem chave de acesso**. `FiscalDocument.chave` recebe
o identificador interno `NFSE-<IBGE>-<Número>` (único por município), e `resposta_bruta["rota"]` marca o
documento como ABRASF — é por ela que cancelamento, eventos e DANFSe sabem que não podem tratá-lo como
nota nacional.

Fora deste fluxo, de propósito:

- `RecepcionarLoteRps` e `ConsultarLoteRps`: o lote do produto (`/v1/lotes`) é linha a linha, com falha
  parcial; o lote ABRASF é tudo-ou-nada. Cada linha do `/v1/lotes` passa aqui por `GerarNfse`; o lote
  ABRASF tem rota própria (`POST /v1/nfse/lotes-rps`, `app/nfse/lote_municipal.py`), que reaproveita
  daqui o preparo do RPS e a persistência da nota. `RecepcionarLoteRpsSincrono` fica só no driver.
- credencial de webservice: o padrão 2.04 não define o mecanismo (ver `CREDENCIAL_SEM_MECANISMO`);
- substituição, eventos do catálogo nacional e DANFSe nacional: não existem para a nota ABRASF.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.contrato_v2 import nfse_municipal
from app.contrato_v2.nfse import ConteudoNfseV2In
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import ErroDeCliente
from app.core.config import Settings
from app.core.vault import obter_cofre
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.nfse import cancelamento_em_voo, evento_em_voo, tentativa
from app.nfse import regime as regimes
from app.nfse.abrasf204.assinatura import ErroAssinaturaAbrasf
from app.nfse.abrasf204.driver import (
    CODIGO_RETORNO_DIVERGENTE,
    DriverAbrasf204,
    PedidoPreparado,
    TransporteSoapAbrasf,
)
from app.nfse.abrasf204.esquema import ErroLeiauteAbrasf
from app.nfse.abrasf204.modelo import (
    CodigoCancelamento,
    Contato,
    CpfCnpj,
    ExigibilidadeIss,
    IdentificacaoPessoa,
    IdentificacaoRps,
    PedidoCancelamento,
    RegimeEspecialTributacao,
    ResponsavelRetencao,
    Rps,
    Servico,
    TipoRps,
    Tomador,
    Valores,
)
from app.nfse.abrasf204.montagem import montar_gerar_nfse, montar_rps
from app.nfse.abrasf204.retorno import NfseRetornada, RetornoAbrasf
from app.nfse.abrasf204.roteamento import (
    PROVEDOR_ABRASF_204,
    Ambiente,
    DecisaoMunicipal,
    Emissor,
    emissor_do_registro,
    resolver_emissor,
)
from app.nfse.adapter import RespostaEvento
from app.nfse.cancelamento import (
    ErroDeCancelamento,
    FalhaLocalDeCancelamento,
    MotivoInvalido,
    _registrar_falha_de_cancelamento,
)
from app.nfse.drivers import CategoriaErro, ResultadoDriver
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from app.nfse.roteamento import DecisaoRota, decidir_rota
from app.nfse.servico import (
    ConfiguracaoFiscalAusente,
    ErroDeEmissao,
    _notificar_autorizacao,
    _registrar_evento,
    _registrar_falha,
    depois_da_rede,
    registrar_sem_desfecho,
)
from notasbr.cadastros import forma_cnpj, forma_cnpj_ou_cpf, normalizar_cnpj

logger = logging.getLogger(__name__)

#: O transporte municipal (mTLS com o A1 do tenant) não sabe enviar credencial de webservice: o padrão ABRASF 2.04
#: não define campo nem cabeçalho para ela. Emissão, consulta, cancelamento e preflight leem daqui.
CREDENCIAL_SUPORTADA = False

#: Valor de `resposta_bruta["rota"]` que marca o documento como NFS-e municipal ABRASF 2.04.
ROTA_ABRASF = PROVEDOR_ABRASF_204

#: Códigos de cancelamento que o contribuinte pode pedir: `tsCodigoCancelamentoNfse` do XSD 2.04, com a descrição da
#: `xsd:documentation`. 3 (erro de assinatura) e 5 (erro de processamento) são de uso restrito da administração
#: tributária (manual ABRASF 2.04, p. 33; tabela de erros: "de uso exclusivo da Prefeitura") e não são oferecidos.
MOTIVOS_CANCELAMENTO_MUNICIPAL: dict[str, str] = {
    "1": "Erro na emissão",
    "2": "Serviço não prestado",
    "4": "Duplicidade da nota",
}


#: O A1 do tenant não abriu (ausente, vencido, ilegível para o TLS): levantadas antes de qualquer conexão.
FALHAS_DO_A1 = (ErroDeCliente, ErroCertificado)

#: Número reservado para um envio que não saiu. Não volta ao contador: o manual pede numeração "sequencial crescente"
#: (ABRASF 2.04, seção 4, p. 7), e a tabela oficial de erros recusa o RPS repetido (E10), sem erro para o que falta
#: (`sources/oficiais/insumos-2026-12-03/nfse-municipal-abrasf/`). Devolver só daria certo sem outra reserva no meio, e
#: poria o mesmo número em dois RPS assinados e gravados.
RPS_SEM_USO = "o número do RPS não foi enviado e não será reutilizado"


async def chamar_sem_excecao(
    chamada: Awaitable[ResultadoDriver], *, locais: tuple[type[Exception], ...] = ()
) -> ResultadoDriver:
    """Chamada ao driver em que qualquer exceção do transporte vira desfecho **ambíguo**, nunca erro 500.

    O driver só trata `ErroTransporteAbrasf`. Uma exceção de outro tipo depois da decisão de enviar não diz
    se o município recebeu o pedido: deixá-la subir desfaria a transação (fatura, número do RPS, protocolo) e
    um reenvio poderia duplicar a nota. Vira resultado do município sem código, que os fluxos já tratam
    consultando o RPS antes de concluir. Só o nome do tipo vai à mensagem: a exceção pode citar segredo.

    `locais` são as exceções que provam que nada saiu: sobem como estão, para quem sabe registrá-las.
    """
    try:
        return await chamada
    except locais:
        raise
    except Exception as exc:
        logger.warning("abrasf204_excecao_no_envio", extra={"tipo": type(exc).__name__})
        return ResultadoDriver(
            sucesso=False,
            mensagem=f"falha inesperada na chamada ao município ({type(exc).__name__}): pode ter sido recebida",
            erro_categoria=CategoriaErro.MUNICIPIO,
        )


def eh_municipal(documento: FiscalDocument) -> bool:
    """O documento foi autorizado pela rota municipal ABRASF?"""
    return (documento.resposta_bruta or {}).get("rota") == ROTA_ABRASF


def chave_municipal(codigo_ibge: str, numero_nfse: str) -> str:
    """Identificador interno da NFS-e municipal, que não tem chave de acesso."""
    return f"NFSE-{codigo_ibge}-{numero_nfse}"


async def resolver(
    sessao: AsyncSession,
    *,
    tenant: Tenant,
    config: TenantFiscalConfig,
    decisao: DecisaoRota,
    settings: Settings,
) -> Emissor:
    """Emissor ABRASF do município da configuração, ou `ErroRotaMunicipal` com código estável."""
    return await resolver_emissor(
        sessao,
        decisao=DecisaoMunicipal(
            codigo_ibge=config.municipio_ibge, ambiente=config.ambiente.value, decisao=decisao
        ),
        tenant_id=tenant.id,
        cofre=obter_cofre(settings),
        credencial_suportada=CREDENCIAL_SUPORTADA,
    )


# ---------------------------------------------------------------------------------------------
# Fatura -> RPS
# ---------------------------------------------------------------------------------------------
def _cpf_cnpj(documento: str, *, papel: str) -> CpfCnpj:
    """CNPJ pelo utilitário do projeto (`normalizar_cnpj`, que aceita o alfanumérico) ou CPF de 11 dígitos."""
    normalizado = normalizar_cnpj(documento)
    if forma_cnpj(normalizado):
        return CpfCnpj(cnpj=normalizado)
    if forma_cnpj_ou_cpf(normalizado):
        return CpfCnpj(cpf=normalizado)
    raise ErroDeEmissao(
        f"documento do {papel} com {len(normalizado)} caracteres: o RPS aceita CPF (11) ou CNPJ (14)"
    )


def _tomador(invoice: Invoice) -> Tomador | None:
    if not (invoice.tomador_documento or invoice.tomador_nome):
        return None
    if not invoice.tomador_nome:
        # `tcDadosTomador/RazaoSocial` é 1-1 no XSD 2.04: sem o nome, não se inventa um.
        raise ErroDeEmissao(
            "tomador sem nome: RazaoSocial é obrigatória no RPS ABRASF 2.04; informe `tomador_nome`"
        )
    return Tomador(
        razao_social=invoice.tomador_nome,
        identificacao=None
        if not invoice.tomador_documento
        else IdentificacaoPessoa(_cpf_cnpj(invoice.tomador_documento, papel="tomador")),
        contato=Contato(email=invoice.tomador_email) if invoice.tomador_email else None,
    )


#: Declarações do RPS que a configuração fiscal precisa trazer: nenhuma é presumida.
CAMPOS_OBRIGATORIOS = ("item_lista_servico", "exigibilidade_iss", "iss_retido", "incentivo_fiscal")
#: Exigibilidades que pedem o município de incidência: 1 exigível, 6 e 7 suspensas (tabela de erros ABRASF 2.04, E311).
_COM_INCIDENCIA = frozenset({1, 6, 7})


def declaracoes_faltando(extra: dict[str, Any], *, do_pedido: bool) -> list[str]:
    """As declarações que a configuração fiscal ainda não traz para a rota municipal; vazia quando nada falta.

    Regra única da emissão e do preflight. Com o conteúdo do contrato v2 (`do_pedido`), só o `incentivo_fiscal` sai da
    configuração; na v1, todas as de `CAMPOS_OBRIGATORIOS` e, com exigibilidade 1, 6 ou 7, `municipio_incidencia`.
    """
    campos = ("incentivo_fiscal",) if do_pedido else CAMPOS_OBRIGATORIOS
    faltando = [campo for campo in campos if extra.get(campo) is None or extra[campo] == ""]
    if (
        not do_pedido
        and not extra.get("municipio_incidencia")
        and "exigibilidade_iss" not in faltando
    ):
        try:
            exige = int(extra["exigibilidade_iss"]) in _COM_INCIDENCIA
        except (TypeError, ValueError):
            exige = False  # a emissão recusa a exigibilidade inválida pelo nome dela
        if exige:
            faltando.append("municipio_incidencia")
    return faltando


def _invalida(campo: str, motivo: str) -> ConfiguracaoFiscalAusente:
    return ConfiguracaoFiscalAusente(
        f"configuração fiscal com `{campo}` inválido em tenant_fiscal_configs.extra: {motivo}"
    )


def _sim_ou_nao(extra: dict[str, Any], campo: str) -> bool:
    valor = extra[campo]
    if not isinstance(valor, bool):
        raise _invalida(campo, "use true ou false")
    return valor


def _servico(extra: dict[str, Any], invoice: Invoice, config: TenantFiscalConfig) -> Servico:
    """`tcDadosServico` com as declarações da configuração. ISS retido exige tomador identificado."""
    faltando = declaracoes_faltando(extra, do_pedido=False)
    if faltando:
        raise ConfiguracaoFiscalAusente(
            "configuração fiscal da rota municipal sem "
            + ", ".join(f"`{c}`" for c in faltando)
            + " em tenant_fiscal_configs.extra: são declarações do RPS ABRASF 2.04 (ItemListaServico, "
            "ExigibilidadeISS, IssRetido, IncentivoFiscal e, com o ISSQN exigível ou suspenso, MunicipioIncidencia) "
            "e não são presumidas"
        )
    try:
        exigibilidade = ExigibilidadeIss(int(extra["exigibilidade_iss"]))
    except (TypeError, ValueError) as exc:
        raise _invalida("exigibilidade_iss", "tsExigibilidadeISS vai de 1 a 7") from exc
    processo = str(extra.get("numero_processo") or "") or None
    if (
        exigibilidade
        in (
            ExigibilidadeIss.SUSPENSA_DECISAO_JUDICIAL,
            ExigibilidadeIss.SUSPENSA_PROCESSO_ADMINISTRATIVO,
        )
        and processo is None
    ):
        raise _invalida(
            "numero_processo", "exigibilidade suspensa (6 ou 7) exige o número do processo"
        )
    retido = _sim_ou_nao(extra, "iss_retido")
    if retido and not invoice.tomador_documento:
        # Responsável pela retenção sem intermediário é o tomador (`tsResponsavelRetencao` 1), que
        # precisa estar identificado. O grupo `Intermediario` não está neste driver.
        raise ErroDeEmissao(
            "ISS retido exige tomador identificado (CPF ou CNPJ): ele é o responsável pela retenção"
        )
    valor = Decimal(invoice.valor_servico)
    desconto = Decimal(invoice.valor_desconto or 0)
    if desconto and desconto >= valor:
        raise ErroDeEmissao(
            "desconto maior ou igual ao valor do serviço: o RPS ficaria com valor não positivo"
        )
    return Servico(
        valores=Valores(valor_servicos=valor, desconto_incondicionado=desconto or None),
        iss_retido=retido,
        responsavel_retencao=ResponsavelRetencao.TOMADOR if retido else None,
        item_lista_servico=str(extra["item_lista_servico"]),
        discriminacao=invoice.descricao_servico,
        codigo_municipio=config.municipio_ibge,
        exigibilidade_iss=exigibilidade,
        codigo_cnae=config.cnae_principal or None,
        municipio_incidencia=str(extra.get("municipio_incidencia") or "") or None,
        codigo_tributacao_municipio=str(extra.get("c_trib_mun") or "") or None,
        numero_processo=processo,
    )


def _rps_do_pedido(
    conteudo: ConteudoNfseV2In,
    config: TenantFiscalConfig,
    *,
    prestador: IdentificacaoPessoa,
    competencia: date,
) -> Rps:
    """O RPS com o conteúdo fiscal que o cliente mandou pelo contrato v2 (ONB-132).

    Da configuração saem a série e o `IncentivoFiscal`: o RPS o exige e o corpo, que é o da DPS, não o tem.
    """
    emitente = conteudo.emitente
    if prestador.cpf_cnpj.cnpj != emitente.CNPJ:
        raise ErroDeEmissao(
            "`emitente.CNPJ` não é o prestador da configuração fiscal deste município: o RPS sai no nome de quem o "
            "cadastro e o certificado identificam"
        )
    opcao = emitente.regTrib.opSimpNac
    rota = decidir_rota(
        aderente_emissor_nacional=config.aderente_emissor_nacional,
        aderente_confirmado=config.aderente_confirmado_em is not None,
        simples_nacional=opcao == "3",
        optante_mei=opcao == "2",
        competencia=competencia.isoformat()[:7],
        ambiente=config.ambiente.value,
    )
    if rota.rota != "municipal":
        raise ErroDeEmissao(
            f"`emitente.regTrib.opSimpNac` {opcao} nesta competência não emite no município: {rota.motivo}"
        )
    extra = dict(config.extra or {})
    if declaracoes_faltando(extra, do_pedido=True):
        raise ConfiguracaoFiscalAusente(
            "configuração fiscal da rota municipal sem `incentivo_fiscal` em tenant_fiscal_configs.extra: o RPS "
            "ABRASF 2.04 exige IncentivoFiscal, e ele não é presumido"
        )
    return nfse_municipal.rps(
        conteudo,
        serie=str(config.serie_dps or "1"),
        emissao=nfse_municipal.data_de_emissao(conteudo),
        competencia=competencia,
        incentivo_fiscal=_sim_ou_nao(extra, "incentivo_fiscal"),
    )


def rps_da_fatura(
    invoice: Invoice,
    config: TenantFiscalConfig,
    *,
    prestador: IdentificacaoPessoa,
    agora: datetime,
    competencia: date,
    regime: regimes.Regime,
) -> Rps:
    """Converte fatura + configuração fiscal em `Rps` 2.04 **ainda sem número** (`numerar` dá o número).

    Toda declaração fiscal vem da configuração (`CAMPOS_OBRIGATORIOS`); ausente ou inválida, a emissão
    recusa com `ConfiguracaoFiscalAusente` — nada é presumido no documento.

    `competencia` é a de `servico.data_da_competencia`, como o `dCompet` do caminho nacional: as duas rotas declaram a
    mesma competência para a mesma fatura. O leiaute ABRASF 2.04 só exige que seja uma data (`xsd:date`).

    A fatura do contrato v2 traz o conteúdo fiscal do cliente, e ele substitui o da configuração.

    `regime` é o do prestador na data de competência (`servico.regime_na_competencia`): `OptanteSimplesNacional` declara
    o regime daquela data, e não o de hoje. A fatura do v2 declara o dela em `emitente.regTrib.opSimpNac`.
    """
    conteudo = nfse_municipal.conteudo_da_fatura(invoice.payload)
    if conteudo is not None:
        return _rps_do_pedido(conteudo, config, prestador=prestador, competencia=competencia)
    extra = dict(config.extra or {})
    servico = _servico(extra, invoice, config)
    especial = extra.get("regime_especial_tributacao")
    return Rps(
        id_declaracao="rps0",
        identificacao=IdentificacaoRps(numero=0, serie=str(config.serie_dps or "1")),
        data_emissao=agora.date(),
        competencia=competencia,
        servico=servico,
        prestador=prestador,
        tomador=_tomador(invoice),
        regime_especial_tributacao=None
        if especial is None
        else RegimeEspecialTributacao(int(especial)),
        optante_simples_nacional=regime.simples_nacional,
        incentivo_fiscal=_sim_ou_nao(extra, "incentivo_fiscal"),
    )


def numerar(rps: Rps, numero: int) -> Rps:
    """O RPS com o número reservado; o `Id` da declaração acompanha o número."""
    return replace(
        rps, id_declaracao=f"rps{numero}", identificacao=replace(rps.identificacao, numero=numero)
    )


def preparar(
    invoice: Invoice,
    config: TenantFiscalConfig,
    *,
    emissor: Emissor,
    prestador_cnpj: str,
    agora: datetime,
    competencia: date,
    regime: regimes.Regime,
) -> Rps:
    """Monta e valida o RPS no XSD **antes** de reservar o número: recusa local não consome numeração.

    A validação usa o número 1 só como marcador de posição (`tsNumeroRps` aceita qualquer inteiro positivo
    de até 15 dígitos, e o número reservado é um deles).
    """
    prestador = IdentificacaoPessoa(
        _cpf_cnpj(prestador_cnpj, papel="prestador"),
        inscricao_municipal=config.inscricao_municipal or emissor.inscricao_municipal,
    )
    rascunho = rps_da_fatura(
        invoice, config, prestador=prestador, agora=agora, competencia=competencia, regime=regime
    )
    try:
        montar_gerar_nfse(montar_rps(numerar(rascunho, 1)))
    except ErroLeiauteAbrasf as exc:
        raise ErroDeEmissao(f"RPS fora do leiaute ABRASF 2.04: {exc}") from exc
    return rascunho


# ---------------------------------------------------------------------------------------------
# Resultado do driver
# ---------------------------------------------------------------------------------------------
def _ambiente(valor: str) -> Ambiente:
    """Ambiente gravado (`AmbienteFiscal.value`) no tipo do registro; `ValueError` fora do enum."""
    return cast(Ambiente, AmbienteFiscal(valor).value)


def _retorno(resultado: ResultadoDriver) -> RetornoAbrasf:
    """O retorno lido. O driver o anexa sempre que o município respondeu no leiaute."""
    retorno: RetornoAbrasf = resultado.extras["retorno"]
    return retorno


#: O município afirma que não conhece o RPS ou que ele não gerou nota ("Erros e Alertas" da ABRASF 2.04: E4 e E91, RPS
#: fora da base de dados; E89, não existe NFS-e para o RPS; E212, NFS-e não encontrada). O E92 ("RPS ainda não
#: convertido em NFS-e", consultar mais tarde) diz o contrário: o RPS está lá.
CODIGOS_RPS_INEXISTENTE = frozenset({"E4", "E89", "E91", "E212"})
#: "RPS já informado": o mesmo número, série e tipo já chegou. Num reenvio, é a nota que falta achar, não recusa.
CODIGO_RPS_JA_INFORMADO = "E10"


def _rps_nao_consta(resultado: ResultadoDriver) -> bool:
    """A consulta por RPS respondeu, só com códigos de RPS ou nota inexistente."""
    return (
        _rejeitado(resultado)
        and {erro.codigo for erro in _retorno(resultado).erros} <= CODIGOS_RPS_INEXISTENTE
    )


def _rejeitado(resultado: ResultadoDriver) -> bool:
    """O município respondeu, no leiaute, com `ListaMensagemRetorno`: recusa definitiva."""
    return resultado.codigo is not None and resultado.codigo != CODIGO_RETORNO_DIVERGENTE


def _rejeicao(resultado: ResultadoDriver, resumo: str, ambiente: str) -> ErroSefin:
    erros = _retorno(resultado).erros
    return ErroSefin(
        TipoErroFiscal.REJEICAO,
        resumo,
        mensagens=[
            MensagemSefin(codigo=erro.codigo, descricao=erro.mensagem, complemento=erro.correcao)
            for erro in erros
        ],
        ambiente=tp_amb(ambiente),
    )


def _ambiguo(resultado: ResultadoDriver, resumo: str) -> ErroSefin:
    return ErroSefin(
        TipoErroFiscal.AMBIGUO,
        resumo,
        mensagens=[MensagemSefin(codigo=resultado.codigo, descricao=resultado.mensagem or "")],
    )


@dataclass(frozen=True, slots=True)
class _Referencia:
    """O que identifica o RPS e o prestador no município: basta para consultar e cancelar."""

    codigo_ibge: str
    rps: IdentificacaoRps
    prestador: IdentificacaoPessoa

    def como_dict(self) -> dict[str, Any]:
        return {
            "rota": ROTA_ABRASF,
            "codigo_ibge": self.codigo_ibge,
            "rps": {
                "numero": self.rps.numero,
                "serie": self.rps.serie,
                "tipo": int(self.rps.tipo),
            },
            "prestador": {
                "cnpj": self.prestador.cpf_cnpj.cnpj,
                "inscricao_municipal": self.prestador.inscricao_municipal,
            },
        }

    @classmethod
    def de_dict(cls, dados: dict[str, Any]) -> _Referencia:
        rps, prestador = dados["rps"], dados["prestador"]
        return cls(
            codigo_ibge=str(dados["codigo_ibge"]),
            rps=IdentificacaoRps(
                numero=int(rps["numero"]), serie=str(rps["serie"]), tipo=TipoRps(int(rps["tipo"]))
            ),
            prestador=IdentificacaoPessoa(
                CpfCnpj(cnpj=prestador["cnpj"]),
                inscricao_municipal=prestador.get("inscricao_municipal"),
            ),
        )


async def _persistir(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    referencia: _Referencia,
    nfse: NfseRetornada,
    retorno: RetornoAbrasf,
    xml_enviado: bytes | None,
    ambiente: Any,
) -> FiscalDocument:
    alertas = [{"codigo": alerta.codigo, "mensagem": alerta.mensagem} for alerta in retorno.alertas]
    documento = FiscalDocument(
        tenant_id=invoice.tenant_id,
        invoice_id=invoice.id,
        tipo_documento=TipoDocumento.NFSE,
        ambiente=ambiente,
        chave=chave_municipal(referencia.codigo_ibge, nfse.numero),
        numero=nfse.numero,
        serie=referencia.rps.serie,
        protocolo=retorno.protocolo,
        xml_assinado=None if xml_enviado is None else xml_enviado.decode("utf-8", errors="replace"),
        xml_autorizado=nfse.xml.decode("utf-8", errors="replace"),
        resposta_bruta={
            **referencia.como_dict(),
            "numero_nfse": nfse.numero,
            "codigo_verificacao": nfse.codigo_verificacao,
            "data_emissao": nfse.data_emissao,
            "alertas": alertas,
        },
        emitido_em=datetime.now(UTC),
    )
    sessao.add(documento)
    invoice.processada_em = datetime.now(UTC)
    invoice.erro = None
    if nfse.cancelada:
        # `NfseCancelamento` no `CompNfse`: a nota existe, mas já foi cancelada no município (pelo portal, por
        # outra substituição). Guardá-la é obrigatório; chamá-la de autorizada, não.
        invoice.status = StatusFatura.CANCELADA
        documento.cancelado_em = datetime.now(UTC)
        await sessao.flush()
        await _registrar_evento(
            sessao,
            invoice,
            "cancelada_no_municipio",
            status="cancelado",
            mensagem=f"NFS-e {nfse.numero} do município {referencia.codigo_ibge} já consta cancelada",
            resposta={"chave": documento.chave, "numero_nfse": nfse.numero},
            fiscal_document_id=documento.id,
        )
        return documento
    invoice.status = StatusFatura.AUTORIZADA
    await sessao.flush()
    await _registrar_evento(
        sessao,
        invoice,
        "autorizada",
        status="autorizado",
        mensagem=f"NFS-e {nfse.numero} do município {referencia.codigo_ibge}",
        resposta={
            "chave": documento.chave,
            "numero_nfse": nfse.numero,
            "codigo_verificacao": nfse.codigo_verificacao,
            "alertas": alertas,
        },
        fiscal_document_id=documento.id,
    )
    await _notificar_autorizacao(sessao, tenant, invoice, documento)
    return documento


def _nota_do_rps(resultado: ResultadoDriver) -> NfseRetornada | None:
    """A NFS-e do RPS. Sucesso de `GerarNfse`/`ConsultarNfsePorRps` é, por definição, ter `CompNfse`."""
    if not resultado.sucesso:
        return None
    return _retorno(resultado).nfses[0]


# ---------------------------------------------------------------------------------------------
# Emissão
# ---------------------------------------------------------------------------------------------
async def emitir(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    config: TenantFiscalConfig,
    emissor: Emissor,
    certificado: CertificadoA1,
    rascunho: Rps,
    numero_rps: int,
    transporte: TransporteSoapAbrasf,
) -> FiscalDocument:
    """`GerarNfse` do RPS preparado (`preparar`) com o número reservado; persiste ou explica o desfecho."""
    rps = numerar(rascunho, numero_rps)
    prestador = rps.prestador
    referencia = _Referencia(
        codigo_ibge=config.municipio_ibge, rps=rps.identificacao, prestador=prestador
    )
    driver = emissor.montar_driver(transporte=transporte, certificado=certificado)
    try:
        preparado = driver.preparar_geracao(rps)
    except (ErroLeiauteAbrasf, ErroAssinaturaAbrasf) as exc:
        # Nada saiu: a recusa é local, e quem chama confirma ou desfaz a transação inteira, como nas outras.
        mensagem = str(exc)
        await _registrar_evento(
            sessao, invoice, "erro_local", mensagem=mensagem, requisicao={"numero_dps": numero_rps}
        )
        invoice.status = StatusFatura.ERRO
        invoice.erro = mensagem
        await sessao.flush()
        raise ErroDeEmissao(mensagem) from exc

    requisicao = {
        **referencia.como_dict(),
        "numero_dps": numero_rps,
        "ambiente": config.ambiente.value,
    }
    evento_id = await tentativa.iniciar(
        sessao,
        invoice,
        requisicao=requisicao,
        xml=preparado.xml.decode("utf-8"),
        mensagem="intenção gravada antes do envio do RPS ao município",
    )
    return await _transmitir(
        sessao,
        tenant,
        invoice,
        driver=driver,
        preparado=preparado,
        referencia=referencia,
        requisicao=requisicao,
        evento_id=evento_id,
    )


async def reenviar(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    requisicao: dict[str, Any],
    xml: bytes,
    evento_id: uuid.UUID,
    transporte: TransporteSoapAbrasf,
    settings: Settings,
) -> FiscalDocument:
    """O mesmo `GerarNfse` (RPS e assinatura) da tentativa anterior, depois de o município dizer que não o conhece."""
    referencia = _Referencia.de_dict(requisicao)
    emissor = await _emissor_da_referencia(
        sessao, tenant, referencia, str(requisicao["ambiente"]), settings
    )
    driver = emissor.montar_driver(transporte=transporte)
    return await _transmitir(
        sessao,
        tenant,
        invoice,
        driver=driver,
        preparado=driver.retomar_geracao(xml, referencia.rps, referencia.prestador),
        referencia=referencia,
        requisicao=requisicao,
        evento_id=evento_id,
        reenvio=True,
    )


async def _encerrar_sem_envio(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice_id: uuid.UUID,
    evento_id: uuid.UUID,
    mensagem: str,
    *,
    requisicao: dict[str, Any],
) -> None:
    """Nada saiu: a fatura vai a `ERRO` com o motivo, e a tentativa deixa de reservar a repetição.

    O número do RPS não volta ao contador, e o evento diz qual ficou sem uso (`RPS_SEM_USO`).

    Confirma aqui: a tentativa já está no banco, e o `rollback` posterior de quem trata recusa local (venda, lote, integração) a
    deixaria em voo. Fatura que outra requisição concluiu ou retomou não é tocada.
    """
    invoice, gravado, dona = await depois_da_rede(sessao, tenant, invoice_id, evento_id)
    if dona and gravado is None:
        await _registrar_evento(
            sessao,
            invoice,
            "erro_local",
            mensagem=f"{mensagem}; {RPS_SEM_USO}",
            requisicao=requisicao,
        )
        invoice.status = StatusFatura.ERRO
        invoice.erro = mensagem
    await sessao.commit()


async def _transmitir(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    driver: DriverAbrasf204,
    preparado: PedidoPreparado,
    referencia: _Referencia,
    requisicao: dict[str, Any],
    evento_id: uuid.UUID,
    reenvio: bool = False,
) -> FiscalDocument:
    """Envia o RPS da tentativa já gravada, sem trava nenhuma, e grava o desfecho com a fatura relida.

    Desfecho ambíguo: o RPS pode ter virado nota, e o município é consultado antes de concluir. No reenvio a recusa
    também é conferida, porque o mesmo RPS já pode ter chegado antes.
    """
    invoice_id = invoice.id
    try:
        resultado = await chamar_sem_excecao(driver.transmitir(preparado), locais=FALHAS_DO_A1)
    except FALHAS_DO_A1 as exc:
        # O A1 não abriu para o mTLS: nenhuma conexão foi feita, e o desfecho é conhecido. É a única falha local que
        # sobra aqui: o RPS já saiu de `preparar_geracao` assinado e validado no XSD, e `transmitir` não monta nada.
        await _encerrar_sem_envio(
            sessao, tenant, invoice_id, evento_id, str(exc), requisicao=requisicao
        )
        raise
    origem = resultado
    nfse = _nota_do_rps(resultado)
    if nfse is None and (reenvio or not _rejeitado(resultado)):
        origem = await chamar_sem_excecao(
            driver.consultar_nfse_por_rps(referencia.rps, referencia.prestador)
        )
        nfse = _nota_do_rps(origem)

    invoice, gravado, dona = await depois_da_rede(sessao, tenant, invoice_id, evento_id)
    if gravado is not None:
        logger.warning(
            "emissao_municipal_resposta_atrasada",
            extra={"invoice_id": str(invoice_id), "chave": gravado.chave},
        )
        return gravado
    if nfse is not None:
        if origem is not resultado:
            logger.warning(
                "emissao_municipal_recuperada",
                extra={"invoice_id": str(invoice_id), "numero_nfse": nfse.numero},
            )
        return await _persistir(
            sessao,
            tenant,
            invoice,
            referencia=referencia,
            nfse=nfse,
            retorno=_retorno(origem),
            xml_enviado=preparado.xml,
            ambiente=invoice.ambiente,
        )
    if not dona:
        raise tentativa.concluida_por_outra()
    # Em qualquer posição: o município pode listar outros erros antes do "RPS já informado".
    ja_informado = (
        reenvio
        and _rejeitado(resultado)
        and any(erro.codigo == CODIGO_RPS_JA_INFORMADO for erro in _retorno(resultado).erros)
    )
    if _rejeitado(resultado) and not ja_informado:
        erro = _rejeicao(resultado, "o município recusou o RPS", invoice.ambiente.value)
        await _registrar_falha(sessao, invoice, erro, numero_dps=requisicao.get("numero_dps"))
        raise erro

    erro = _ambiguo(resultado, "o município não confirmou o RPS e a consulta não achou a nota")
    await registrar_sem_desfecho(sessao, invoice, erro, requisicao)
    raise erro


# ---------------------------------------------------------------------------------------------
# Consulta (reconciliação)
# ---------------------------------------------------------------------------------------------
async def _reler_fatura(sessao: AsyncSession, invoice: Invoice) -> Invoice:
    """A fatura como está gravada agora, travada até o fim da transação (`populate_existing`: o objeto da sessão
    pode ser de antes da rede)."""
    relida: Invoice = (
        await sessao.scalars(
            select(Invoice)
            .where(Invoice.tenant_id == invoice.tenant_id, Invoice.id == invoice.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    return relida


async def _emissor_da_referencia(
    sessao: AsyncSession, tenant: Tenant, referencia: _Referencia, ambiente: str, settings: Settings
) -> Emissor:
    """O emissor do município **onde o RPS foi enviado**, pelo registro, sem refazer a decisão de rota."""
    return await emissor_do_registro(
        sessao,
        codigo_ibge=referencia.codigo_ibge,
        ambiente=_ambiente(ambiente),
        tenant_id=tenant.id,
        cofre=obter_cofre(settings),
        credencial_suportada=CREDENCIAL_SUPORTADA,
    )


async def consultar_e_concluir(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    requisicao: dict[str, Any],
    xml_enviado: bytes | None,
    transporte: TransporteSoapAbrasf,
    settings: Settings,
) -> tuple[Invoice, bool]:
    """`ConsultarNfsePorRps` do RPS gravado na tentativa; conclui a fatura se a nota existir. O segundo valor diz se o
    município afirmou que não conhece o RPS (`CODIGOS_RPS_INEXISTENTE`).

    Pergunta ao município **onde o RPS foi enviado**, pelo registro, sem refazer a decisão de rota: a
    configuração pode ter mudado depois, a nota não. `invoice` chega **sem trava**: toda pergunta ao município (a
    nota do RPS e, na substituição, a nota antiga) vem antes; a fatura é relida travada só para gravar, e quem
    encontra a fatura já concluída (outra reconciliação, resposta atrasada) devolve o que está gravado.
    """
    referencia = _Referencia.de_dict(requisicao)
    emissor = await _emissor_da_referencia(
        sessao, tenant, referencia, str(requisicao["ambiente"]), settings
    )
    driver = emissor.montar_driver(transporte=transporte)
    consulta = await chamar_sem_excecao(
        driver.consultar_nfse_por_rps(referencia.rps, referencia.prestador)
    )
    nfse = _nota_do_rps(consulta)
    if nfse is None:
        logger.warning(
            "reconciliacao_municipal_inconclusiva",
            extra={"invoice_id": str(invoice.id), "codigo": consulta.codigo},
        )
        return invoice, _rps_nao_consta(consulta)
    substitui = requisicao.get("substitui")
    cancelada = (
        await substituida_cancelada(sessao, tenant, substitui, driver=driver)
        if substitui is not None
        else False
    )

    invoice = await _reler_fatura(sessao, invoice)
    if invoice.status is not StatusFatura.PROCESSANDO:
        logger.warning(
            "reconciliacao_municipal_resposta_atrasada",
            extra={"invoice_id": str(invoice.id), "status": invoice.status.value},
        )
        return invoice, False
    await _persistir(
        sessao,
        tenant,
        invoice,
        referencia=referencia,
        nfse=nfse,
        retorno=_retorno(consulta),
        xml_enviado=xml_enviado,
        ambiente=invoice.ambiente,
    )
    if substitui is not None:
        await registrar_confirmacao(sessao, tenant, invoice, substitui, cancelada=cancelada)
    logger.warning(
        "emissao_municipal_reconciliada",
        extra={"invoice_id": str(invoice.id), "numero_nfse": nfse.numero},
    )
    return invoice, False


# ---------------------------------------------------------------------------------------------
# Substituição (o município cancela a substituída ao gerar a substituta)
# ---------------------------------------------------------------------------------------------
async def _original(
    sessao: AsyncSession, tenant: Tenant, substitui: dict[str, Any]
) -> tuple[Invoice, FiscalDocument]:
    """A fatura substituída (travada) e o documento dela, pelo `{"invoice_id", "numero_nfse"}` do pedido."""
    original = (
        await sessao.execute(
            select(Invoice)
            .where(Invoice.tenant_id == tenant.id, Invoice.id == uuid.UUID(substitui["invoice_id"]))
            .with_for_update()
            # O objeto da sessão pode ser de antes da rede: o estado que decide é o gravado agora.
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    documento = (
        await sessao.execute(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant.id, FiscalDocument.invoice_id == original.id
            )
        )
    ).scalar_one()
    return original, documento


async def cancelar_substituida(
    sessao: AsyncSession,
    tenant: Tenant,
    nova: Invoice,
    substitui: dict[str, Any],
    *,
    confirmado_por: str,
    xml: bytes | None = None,
) -> None:
    """Marca como `CANCELADA` a fatura que a NFS-e `nova` substituiu, com o evento `substituicao`.

    O município é quem cancela a nota ao gerar a substituta; aqui só se acompanha o estado local. Quem já
    foi cancelada por outro caminho não ganha segundo evento.
    """
    original, documento = await _original(sessao, tenant, substitui)
    if original.status is StatusFatura.CANCELADA:
        return
    original.status = StatusFatura.CANCELADA
    original.erro = None
    documento.cancelado_em = datetime.now(UTC)
    sessao.add(
        InvoiceEvent(
            tenant_id=tenant.id,
            invoice_id=original.id,
            fiscal_document_id=documento.id,
            tipo="substituicao",
            sequencia=1,
            status="registrado",
            mensagem=f"NFS-e {substitui['numero_nfse']} substituída pela fatura {nova.id}"[:500],
            xml_evento=None if xml is None else xml.decode("utf-8", errors="replace"),
            requisicao={
                "rota": ROTA_ABRASF,
                "chave": documento.chave,
                "numero_nfse": substitui["numero_nfse"],
                "substituta_invoice_id": str(nova.id),
            },
            resposta={"confirmado_por": confirmado_por},
        )
    )
    await sessao.flush()


async def _nota_substituida(
    sessao: AsyncSession, tenant: Tenant, substitui: dict[str, Any], *, driver: DriverAbrasf204
) -> NfseRetornada | None:
    """A NFS-e antiga como o município a mostra agora (`ConsultarNfsePorRps`), ou `None` quando a resposta não prova
    nada: ilegível, sem nota, de outro RPS ou prestador (o driver recusa) ou de outro número.

    Só lê, sem trava: a pergunta vai à rede, e trava nenhuma atravessa a rede (`app/db/documento_travado.py`).
    """
    documento = (
        await sessao.execute(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant.id,
                FiscalDocument.invoice_id == uuid.UUID(substitui["invoice_id"]),
            )
        )
    ).scalar_one()
    antiga = _Referencia.de_dict(documento.resposta_bruta or {})
    consulta = await chamar_sem_excecao(driver.consultar_nfse_por_rps(antiga.rps, antiga.prestador))
    nota = _nota_do_rps(consulta)
    # O driver já confere RPS e prestador; o número também tem de ser o da nota substituída. Nota de outro número é
    # inconclusiva, nunca "a troca não aconteceu".
    if nota is not None and nota.numero != str(substitui["numero_nfse"]):
        logger.warning(
            "substituicao_municipal_outra_nota",
            extra={"esperada": str(substitui["numero_nfse"]), "devolvida": nota.numero},
        )
        return None
    return nota


async def substituida_cancelada(
    sessao: AsyncSession, tenant: Tenant, substitui: dict[str, Any], *, driver: DriverAbrasf204
) -> bool:
    """A NFS-e antiga consta cancelada no município (`NfseCancelamento` no `CompNfse`)? Só lê, sem trava."""
    nota = await _nota_substituida(sessao, tenant, substitui, driver=driver)
    return nota is not None and nota.cancelada


async def reconciliar_confirmacao(
    sessao: AsyncSession,
    tenant: Tenant,
    substituta: Invoice,
    vinculo: dict[str, Any],
    *,
    transporte: TransporteSoapAbrasf,
    settings: Settings,
) -> Invoice:
    """Resolve o `substituicao_a_confirmar` da NFS-e que a `substituta` (autorizada) deveria ter substituído.

    A mesma regra da nacional (`app/nfse/substituicao.py::reconciliar_confirmacao`): pergunta ao município, sem
    trava, a NFS-e antiga; depois relê com trava (substituta, depois substituída) e grava:

    - a antiga consta cancelada (`NfseCancelamento`): a troca aconteceu, ela vira `CANCELADA` com o evento
      `substituicao`;
    - a antiga consta ativa: a troca não aconteceu, evento `substituicao_nao_ocorreu` e ela fica livre para outra
      substituição;
    - sem resposta legível: nada muda, o bloqueio continua.
    """
    from app.nfse.substituicao import confirmacao_aberta

    substitui = {
        "invoice_id": str((substituta.payload or {})["substitui_invoice_id"]),
        "numero_nfse": str(vinculo["numero_nfse"]),
    }
    documento = (
        await sessao.execute(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant.id, FiscalDocument.invoice_id == substituta.id
            )
        )
    ).scalar_one()
    emissor = await emissor_do_registro(
        sessao,
        codigo_ibge=_Referencia.de_dict(documento.resposta_bruta or {}).codigo_ibge,
        ambiente=_ambiente(substituta.ambiente.value),
        tenant_id=tenant.id,
        cofre=obter_cofre(settings),
        credencial_suportada=CREDENCIAL_SUPORTADA,
    )
    nota = await _nota_substituida(
        sessao, tenant, substitui, driver=emissor.montar_driver(transporte=transporte)
    )
    if nota is None:
        logger.warning(
            "substituicao_municipal_confirmacao_inconclusiva",
            extra={"invoice_id": str(substituta.id)},
        )
        return substituta

    substituta = await _reler_fatura(sessao, substituta)
    original, _ = await _original(sessao, tenant, substitui)
    if await confirmacao_aberta(sessao, original.id) != vinculo:
        return substituta  # outra reconciliação resolveu enquanto o município respondia
    if nota.cancelada:
        await cancelar_substituida(
            sessao, tenant, substituta, substitui, confirmado_por="ConsultarNfsePorRps"
        )
        return substituta
    await _registrar_evento(
        sessao,
        original,
        "substituicao_nao_ocorreu",
        status="nao_ocorreu",
        mensagem=(
            f"o município mostra a NFS-e {substitui['numero_nfse']} ativa, sem NfseCancelamento: a troca pela "
            f"substituta {substituta.id} não aconteceu e a nota pode ser substituída"
        ),
        requisicao=vinculo,
    )
    return substituta


async def registrar_confirmacao(
    sessao: AsyncSession,
    tenant: Tenant,
    nova: Invoice,
    substitui: dict[str, Any],
    *,
    cancelada: bool,
) -> None:
    """Grava, depois da rede e com a substituída travada, o que a consulta da NFS-e antiga mostrou.

    Achar a nota nova não prova o cancelamento da antiga. Só a consulta dela autoriza cancelar a fatura
    local; sem essa confirmação a antiga fica `AUTORIZADA`, com o evento `substituicao_a_confirmar` e a
    próxima ação, e nenhum estado é inventado.
    """
    if cancelada:
        await cancelar_substituida(
            sessao, tenant, nova, substitui, confirmado_por="ConsultarNfsePorRps"
        )
        return
    original, _ = await _original(sessao, tenant, substitui)
    await _registrar_evento(
        sessao,
        original,
        "substituicao_a_confirmar",
        status="a_confirmar",
        mensagem=(
            f"a NFS-e {substitui['numero_nfse']} não consta cancelada no município, embora a substituta "
            f"{nova.id} exista: consulte-a no município e, se continuar ativa, cancele-a em "
            "POST /v1/emissoes/{id}/cancelamento"
        ),
        requisicao={"substituta_invoice_id": str(nova.id), "numero_nfse": substitui["numero_nfse"]},
    )


# ---------------------------------------------------------------------------------------------
# Cancelamento
# ---------------------------------------------------------------------------------------------
def conferir_motivo(c_motivo: str) -> None:
    if c_motivo not in MOTIVOS_CANCELAMENTO_MUNICIPAL:
        aceitos = ", ".join(sorted(MOTIVOS_CANCELAMENTO_MUNICIPAL))
        raise MotivoInvalido(
            f"NFS-e municipal ABRASF 2.04: código de cancelamento deve ser um de {aceitos} "
            f"(tsCodigoCancelamentoNfse); recebeu {c_motivo!r}"
        )


async def cancelar(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    documento: FiscalDocument,
    *,
    c_motivo: str,
    x_motivo: str,
    transporte: TransporteSoapAbrasf,
    settings: Settings,
) -> RespostaEvento:
    """`CancelarNfse` com o pedido assinado pelo prestador (manual 2.04, 7.2.4 e 7.3.5).

    `c_motivo` aqui é o `tsCodigoCancelamentoNfse` do XSD 2.04 (1 a 5), não o `cMotivo` do leiaute
    nacional. `x_motivo` não existe no pedido ABRASF: fica só no evento local.
    """
    conferir_motivo(c_motivo)
    dados = documento.resposta_bruta or {}
    referencia = _Referencia.de_dict(dados)
    numero = str(dados["numero_nfse"])
    emissor = await emissor_do_registro(
        sessao,
        codigo_ibge=referencia.codigo_ibge,
        ambiente=_ambiente(documento.ambiente.value),
        tenant_id=tenant.id,
        cofre=obter_cofre(settings),
        credencial_suportada=CREDENCIAL_SUPORTADA,
    )

    registro_cert = await certificados.ativo(sessao, tenant.id)
    if registro_cert is None:
        raise ErroDeCancelamento(
            "nenhum certificado A1 ativo: o pedido de cancelamento precisa ser assinado "
            "por quem responde pela nota"
        )
    certificado = await certificados.abrir_para_uso(
        sessao, registro_cert, operacao="cancelamento", settings=settings
    )
    cnpj = referencia.prestador.cpf_cnpj.cnpj or ""
    if normalizar_cnpj(certificado.cnpj) != normalizar_cnpj(cnpj):
        raise ErroDeCancelamento(
            "o certificado A1 ativo não é do prestador da NFS-e municipal; o pedido de "
            "cancelamento ABRASF é assinado pelo próprio prestador"
        )

    driver = emissor.montar_driver(transporte=transporte, certificado=certificado)
    pedido = PedidoCancelamento(
        id_pedido=f"canc{numero}",
        numero_nfse=int(numero),
        cpf_cnpj=CpfCnpj(cnpj=cnpj),
        inscricao_municipal=referencia.prestador.inscricao_municipal,
        codigo_municipio=referencia.codigo_ibge,
        codigo_cancelamento=CodigoCancelamento(int(c_motivo)),
    )
    try:
        preparado = driver.preparar_cancelamento(pedido)
    except (ErroLeiauteAbrasf, ErroAssinaturaAbrasf) as exc:
        mensagem = str(exc)
        await _registrar_falha_de_cancelamento(
            sessao, invoice, ErroSefin(TipoErroFiscal.VALIDACAO_LOCAL, mensagem)
        )
        raise FalhaLocalDeCancelamento(mensagem) from exc
    requisicao = {
        "rota": ROTA_ABRASF,
        "id_pedido": pedido.id_pedido,
        "codigo_cancelamento": c_motivo,
        "x_motivo": x_motivo,
        "chave": documento.chave,
        "numero_nfse": numero,
        "codigo_ibge": referencia.codigo_ibge,
    }
    invoice_id = invoice.id
    em_voo = await cancelamento_em_voo.iniciar(
        sessao, tenant, invoice, requisicao=requisicao, xml=preparado.xml
    )
    if em_voo is None:
        raise ErroDeCancelamento("esta fatura já está cancelada")
    local: Exception | None = None
    resultado, nota = None, None
    try:
        resultado, nota = await _cancelar_no_municipio(
            driver, preparado, referencia, numero=numero, consultar_antes=em_voo.consultar_antes
        )
    except FALHAS_DO_A1 as exc:
        local = exc

    invoice, dona = await cancelamento_em_voo.depois_da_rede(sessao, tenant, invoice_id, em_voo)
    if invoice.status is StatusFatura.CANCELADA:
        # Outra requisição gravou o cancelamento enquanto esta esperava: ele vale, e nada é gravado de novo.
        return RespostaEvento(evento_xml=b"")
    if local is not None:
        # O A1 não abriu para o mTLS: nada saiu. Confirma já, para a repetição não esperar a reserva.
        if dona:
            # Havia um pedido anterior sem desfecho? Ele continua sem desfecho: a dúvida passa para este.
            tipo = (
                TipoErroFiscal.AMBIGUO if em_voo.consultar_antes else TipoErroFiscal.VALIDACAO_LOCAL
            )
            await _registrar_falha_de_cancelamento(sessao, invoice, ErroSefin(tipo, str(local)))
        await sessao.commit()
        raise local
    if resultado is not None and resultado.sucesso:
        data = _retorno(resultado).data_hora_cancelamento
        xml, confirmacao = resultado.xml_retorno or b"", "CancelarNfse"
    elif nota is not None and nota.cancelada:
        logger.warning(
            "cancelamento_municipal_recuperado",
            extra={"invoice_id": str(invoice.id), "numero_nfse": numero},
        )
        # A consulta confirma o estado, não traz o retorno do pedido: o XML da nota não é o do evento.
        data, xml, confirmacao = None, b"", "ConsultarNfsePorRps"
    else:
        if not dona:
            raise cancelamento_em_voo.concluido_por_outra()
        if resultado is None:
            erro = ErroSefin(
                TipoErroFiscal.AMBIGUO,
                "o cancelamento anterior ficou sem desfecho e a consulta do RPS não mostrou a nota; nada foi reenviado",
            )
        elif _rejeitado(resultado) and (nota is not None or not em_voo.consultar_antes):
            erro = _rejeicao(
                resultado, "o município recusou o cancelamento", documento.ambiente.value
            )
        else:
            erro = _ambiguo(resultado, "o município não confirmou o cancelamento")
        # Em dúvida, o retorno recebido (ilegível, ou de outra nota) fica na trilha para diagnóstico.
        recebido = resultado.xml_retorno if resultado is not None and erro.transitorio else None
        await _registrar_falha_de_cancelamento(sessao, invoice, erro, xml_recebido=recebido)
        raise erro
    _gravar_cancelamento(
        sessao,
        invoice,
        documento,
        requisicao=requisicao,
        xml=xml,
        data=data,
        confirmacao=confirmacao,
    )
    await sessao.flush()
    logger.info(
        "nfse_municipal_cancelada", extra={"invoice_id": str(invoice.id), "numero_nfse": numero}
    )
    return RespostaEvento(evento_xml=xml, data_processamento=data)


async def reconsultar_cancelamento(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    documento: FiscalDocument,
    *,
    iniciado: InvoiceEvent,
    transporte: TransporteSoapAbrasf,
    settings: Settings,
) -> tuple[InvoiceEvent | None, bool]:
    """O desfecho do pedido de cancelamento `iniciado`, pela consulta da nota. Só pergunta, nunca reenvia.

    `(linha registrada, False)` com a nota cancelada no município; `(None, True)` com a nota ativa, a única resposta que
    prova que o pedido não valeu; `(None, False)` sem resposta que identifique a nota. Quem chama confirma a transação.
    """
    gravado = await evento_em_voo.registrada(sessao, invoice.id, cancelamento_em_voo.PASSOS)
    if gravado is not None:
        return gravado, False
    dados = documento.resposta_bruta or {}
    referencia = _Referencia.de_dict(dados)
    emissor = await _emissor_da_referencia(
        sessao, tenant, referencia, documento.ambiente.value, settings
    )
    driver = emissor.montar_driver(transporte=transporte)
    await sessao.commit()
    nota = _nota_do_rps(
        await chamar_sem_excecao(
            driver.consultar_nfse_por_rps(referencia.rps, referencia.prestador), locais=FALHAS_DO_A1
        )
    )
    if nota is None or int(nota.numero) != int(dados["numero_nfse"]):
        return None, False
    if not nota.cancelada:
        return None, True
    invoice = await _reler_fatura(sessao, invoice)
    gravado = await evento_em_voo.registrada(sessao, invoice.id, cancelamento_em_voo.PASSOS)
    if gravado is None and invoice.status is StatusFatura.CANCELADA:
        # Cancelada por outro caminho (a substituta): não foi este pedido.
        return None, True
    if gravado is None:
        gravado = _gravar_cancelamento(
            sessao,
            invoice,
            documento,
            requisicao=dict(iniciado.requisicao or {}),
            xml=b"",
            data=None,
            confirmacao="ConsultarNfsePorRps",
        )
        await sessao.flush()
    return gravado, False


def _gravar_cancelamento(
    sessao: AsyncSession,
    invoice: Invoice,
    documento: FiscalDocument,
    *,
    requisicao: dict[str, Any],
    xml: bytes,
    data: str | None,
    confirmacao: str,
) -> InvoiceEvent:
    """A nota cancelada, com o que a provou. Com a fatura travada."""
    invoice.status = StatusFatura.CANCELADA
    invoice.erro = None
    documento.cancelado_em = datetime.now(UTC)
    linha = InvoiceEvent(
        tenant_id=invoice.tenant_id,
        invoice_id=invoice.id,
        fiscal_document_id=documento.id,
        tipo=cancelamento_em_voo.REGISTRADO,
        sequencia=1,
        status="registrado",
        mensagem=f"CodigoCancelamento {requisicao.get('codigo_cancelamento')}: {requisicao.get('x_motivo')}"[
            :500
        ],
        xml_evento=xml.decode("utf-8", errors="replace") or None,
        requisicao=requisicao,
        resposta={"data_processamento": data, "confirmado_por": confirmacao},
    )
    sessao.add(linha)
    return linha


async def _cancelar_no_municipio(
    driver: DriverAbrasf204,
    preparado: PedidoPreparado,
    referencia: _Referencia,
    *,
    numero: str,
    consultar_antes: bool,
) -> tuple[ResultadoDriver | None, NfseRetornada | None]:
    """Toda a rede do cancelamento, sem trava nenhuma: `(resultado do envio, a nota como o município a mostra)`.

    Com pedido anterior sem desfecho, a nota é consultada antes: cancelada, é a prova; ativa, o pedido sai de novo; sem
    nota na resposta, nada é enviado (`resultado` é `None`). Depois do envio, desfecho ambíguo é consultado, e a recusa
    também quando havia dúvida anterior. `FALHAS_DO_A1` sobem enquanto nada foi enviado; na consulta
    depois do envio são consulta sem resposta, porque o pedido já saiu.

    A identidade é provada dos dois lados: no retorno do pedido, o driver exige número, CNPJ e município da nota pedida;
    na consulta, RPS e prestador (e o `NfseCancelamento` da própria nota), e aqui o número que o município deu a ela.
    """

    async def consultar(*, locais: tuple[type[Exception], ...] = ()) -> NfseRetornada | None:
        nota = _nota_do_rps(
            await chamar_sem_excecao(
                driver.consultar_nfse_por_rps(referencia.rps, referencia.prestador), locais=locais
            )
        )
        if nota is not None and int(nota.numero) != int(numero):
            logger.warning(
                "cancelamento_municipal_outra_nota",
                extra={"esperada": numero, "devolvida": nota.numero},
            )
            return None
        return nota

    if consultar_antes:
        nota = await consultar(locais=FALHAS_DO_A1)
        if nota is None or nota.cancelada:
            return None, nota
    resultado = await chamar_sem_excecao(driver.transmitir(preparado), locais=FALHAS_DO_A1)
    if resultado.sucesso or (_rejeitado(resultado) and not consultar_antes):
        return resultado, None
    return resultado, await consultar()
