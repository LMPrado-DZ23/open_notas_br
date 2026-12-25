"""NFS-e municipal em lote: `RecepcionarLoteRps` (assíncrono) e `ConsultarLoteRps` (ABRASF 2.04).

Manual 2.04, 5.2 e 6.1.2: o lote é **tudo-ou-nada** ("um único erro provoca a rejeição de todo o lote"), a
recepção só devolve um **protocolo** e as NFS-e saem depois, na consulta do lote. Por isso o lote é um
recurso próprio (`nfse_lotes_municipais`) e não passa pelo `/v1/lotes`, que é linha a linha com falha
parcial. Cada item do lote é uma fatura, como na emissão síncrona, e termina como ela: `AUTORIZADA` com o
`FiscalDocument` da nota, ou `REJEITADA` com os códigos do município.

Garantias, na mesma ordem do caminho síncrono (`app/nfse/emissao_municipal.py`):

1. **Recusa antes do certificado e do número**: configuração, rota e registro do município primeiro.
2. **Lote inteiro validado no XSD antes de sair**: cada RPS (`preparar`) e o `EnviarLoteRpsEnvio` assinado
   (driver). Falha local não persiste nada nem consome número de RPS: a requisição inteira volta.
3. **Protocolo persistido** na mesma transação das faturas, para a consulta acontecer em outra requisição.
4. **Desfecho ambíguo consultado antes de qualquer conclusão**: sem protocolo legível, cada RPS é perguntado
   ao município (`ConsultarNfsePorRps`; o RPS já convertido em nota não é reenviado, manual 6.1.2). O que o
   município ainda não mostra fica `PROCESSANDO` com o evento `timeout_ambiguo` — o mesmo que a
   reconciliação da fatura usa — e o lote em `AMBIGUO`. Nunca há reenvio automático: a mesma
   `Idempotency-Key` devolve o lote que já existe. A resposta definitiva que chega depois dessa consulta
   (protocolo, notas do síncrono, recusa) ainda resolve o lote `AMBIGUO`, só nos itens pendentes.
5. **Consulta até o fim**: `consultar` pergunta uma vez por chamada. Situação 1 ou 2 mantém o lote
   `ENVIADO`; 3 rejeita todos os itens; 4 persiste as notas conferidas contra os RPS enviados (nota de
   outro RPS ou de outro prestador vira `RETORNO_NAO_CORRESPONDE` e não conclui nada).

O número do lote (`NumeroLote`) é do contribuinte (manual 5.2): usa o número do primeiro RPS, que o
contador da configuração fiscal já garante único por município e ambiente.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.contrato_v2 import nfse_municipal
from app.core.ambiente import tp_amb
from app.core.config import Settings
from app.core.transmissao import MODELO_NFSE_MUNICIPAL, exigir_producao_habilitada
from app.core.vault import obter_cofre
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import Invoice
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal, StatusLoteMunicipal
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.nfse import emissao_municipal, pedido_v2
from app.nfse import regime as regimes
from app.nfse.abrasf204.assinatura import ErroAssinaturaAbrasf
from app.nfse.abrasf204.driver import DriverAbrasf204, TransporteSoapAbrasf
from app.nfse.abrasf204.esquema import ErroLeiauteAbrasf
from app.nfse.abrasf204.modelo import IdentificacaoPessoa, IdentificacaoRps, Lote, TipoRps
from app.nfse.abrasf204.retorno import Mensagem, NfseRetornada, RetornoAbrasf, SituacaoLote
from app.nfse.abrasf204.roteamento import emissor_do_registro
from app.nfse.competencia import mes_pedido
from app.nfse.constants import FUSO_BR
from app.nfse.drivers import ResultadoDriver
from app.nfse.emissao_municipal import (
    FALHAS_DO_A1,
    RPS_SEM_USO,
    _nota_do_rps,
    _persistir,
    _Referencia,
    _rejeitado,
    _retorno,
    chamar_sem_excecao,
)
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from app.nfse.rastro_emissao import registrar_laudo
from app.nfse.roteamento import decidir_rota
from app.nfse.schemas import LoteRpsIn
from app.nfse.servico import (
    CertificadoAusente,
    ErroDeEmissao,
    RepresentacaoNaoAutorizada,
    _config_do_tenant,
    _registrar_evento,
    _registrar_falha,
    _reservar_numero_dps_no_banco,
    data_da_competencia,
    regime_na_competencia,
)
from notasbr.cadastros import normalizar_cnpj

logger = logging.getLogger(__name__)


def _regime(
    fatura: Invoice, config: TenantFiscalConfig, competencia: date, hoje: date
) -> regimes.Regime:
    """O regime do item na competência: o que o pedido do v2 declara ou, sem ele, o do cadastro naquela data."""
    conteudo = nfse_municipal.conteudo_da_fatura(fatura.payload)
    if conteudo is not None:
        return pedido_v2.regime(conteudo)
    return regime_na_competencia(config, competencia, hoje)


#: Resumo da recusa de cada item: o município rejeita o lote inteiro por um único erro (manual 2.04, 5.2).
MENSAGEM_ENVIO_INTERROMPIDO = "a resposta do envio ainda não estava registrada (envio interrompido ou ainda na rede); consultado por RPS"
RESUMO_RECUSA = "o município recusou o lote: um único erro rejeita todos os RPS (manual 2.04, 5.2)"

#: A resposta definitiva do envio (protocolo, notas do síncrono, recusa) resolve o lote que ainda não tem desfecho:
#: `ENVIANDO` ou `AMBIGUO` (a consulta por RPS feita enquanto o envio estava na rede não achou todas as notas).
#: Lote com protocolo (`ENVIADO`) ou concluído não é sobrescrito; resposta ambígua só mexe em `ENVIANDO`. Item que a
#: consulta já concluiu fica como está: só os `PROCESSANDO` recebem o desfecho.
_RESOLVIVEIS_PELA_RESPOSTA = (StatusLoteMunicipal.ENVIANDO, StatusLoteMunicipal.AMBIGUO)
_RESOLVIVEIS_PELA_AMBIGUA = (StatusLoteMunicipal.ENVIANDO,)


def _fatura(tenant: Tenant, dados: LoteRpsIn, indice: int, chave: str, hoje: date) -> Invoice:
    item = dados.itens[indice]
    return Invoice(
        tenant_id=tenant.id,
        idempotency_key=chave,
        status=StatusFatura.PENDENTE,
        tipo_documento=TipoDocumento.NFSE,
        ambiente=dados.ambiente,
        valor_servico=item.valor,
        descricao_servico=item.descricao,
        competencia=mes_pedido(item.competencia, item.data_competencia, hoje),
        tomador_documento=item.tomador_documento,
        tomador_nome=item.tomador_nome,
        tomador_email=str(item.tomador_email) if item.tomador_email else None,
        referencia_externa=item.referencia_externa,
        payload=item.model_dump(mode="json"),
    )


def _referencia(lote: NfseLoteMunicipal, item: dict[str, Any]) -> _Referencia:
    """O RPS do item e o prestador do lote: o que basta para consultar o município."""
    return _Referencia.de_dict(
        {"codigo_ibge": lote.codigo_ibge, "rps": item["rps"], "prestador": lote.prestador}
    )


def _prestador(lote: NfseLoteMunicipal) -> IdentificacaoPessoa:
    return _referencia(lote, lote.itens[0]).prestador


async def _reler(sessao: AsyncSession, lote: NfseLoteMunicipal) -> NfseLoteMunicipal:
    """O lote como está gravado agora, travado até o fim da transação."""
    relido: NfseLoteMunicipal = (
        await sessao.scalars(
            select(NfseLoteMunicipal)
            .where(NfseLoteMunicipal.tenant_id == lote.tenant_id, NfseLoteMunicipal.id == lote.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    return relido


async def _faturas(
    sessao: AsyncSession, lote: NfseLoteMunicipal, *, travar: bool = True
) -> list[Invoice]:
    """As faturas do lote, na ordem dos itens, lidas agora; com `travar`, travadas até o fim da transação."""
    ids = [uuid.UUID(item["invoice_id"]) for item in lote.itens]
    consulta = select(Invoice).where(Invoice.tenant_id == lote.tenant_id, Invoice.id.in_(ids))
    if travar:
        consulta = consulta.with_for_update()
    encontradas = {
        fatura.id: fatura
        for fatura in await sessao.scalars(consulta.execution_options(populate_existing=True))
    }
    return [encontradas[invoice_id] for invoice_id in ids]


def _do_rps(erro: Mensagem, item: dict[str, Any]) -> bool:
    """A mensagem do município é do RPS do item (`ListaMensagemRetornoLote`) ou do lote inteiro."""
    if erro.rps is None:
        return True
    numero, serie, tipo = erro.rps
    rps = item["rps"]
    return (int(numero), serie, int(tipo)) == (rps["numero"], rps["serie"], rps["tipo"])


async def _rejeitar(
    sessao: AsyncSession,
    lote: NfseLoteMunicipal,
    faturas: Sequence[Invoice],
    erros: Sequence[Mensagem],
) -> None:
    """Os itens ainda `PROCESSANDO` viram `REJEITADA`: cada um com as mensagens do seu RPS e as do lote.

    Um erro de qualquer RPS rejeita o lote inteiro (manual 2.04, 5.2). O item sem mensagem própria leva as
    dos outros RPS, com o RPS de origem: nenhum item fica rejeitado sem um código para o operador agir. Item
    que a reconciliação da fatura já concluiu fica como está: a recusa não desfaz nota que o município mostrou.
    """
    lote.status = StatusLoteMunicipal.REJEITADO
    for item, fatura in zip(lote.itens, faturas, strict=True):
        if fatura.status is not StatusFatura.PROCESSANDO:
            continue
        proprias = [m for m in erros if _do_rps(m, item)]
        erro = ErroSefin(
            TipoErroFiscal.REJEICAO,
            RESUMO_RECUSA,
            mensagens=[
                MensagemSefin(
                    codigo=m.codigo,
                    descricao=m.mensagem
                    if proprias
                    else f"RPS {m.rps[0] if m.rps else '?'}: {m.mensagem}",
                    complemento=m.correcao,
                )
                for m in proprias or erros
            ],
            ambiente=tp_amb(lote.ambiente.value),
        )
        await _registrar_falha(sessao, fatura, erro)


def _identificacao(item: dict[str, Any]) -> IdentificacaoRps:
    rps = item["rps"]
    return IdentificacaoRps(numero=rps["numero"], serie=rps["serie"], tipo=TipoRps(rps["tipo"]))


def _nota_do_item(retorno: RetornoAbrasf, item: dict[str, Any]) -> NfseRetornada:
    """A nota que o município devolveu para o RPS do item (o driver já conferiu que existe uma por RPS)."""
    rps = item["rps"]
    return next(
        nota
        for nota in retorno.nfses
        if nota.rps is not None and (int(nota.rps[0]), nota.rps[1]) == (rps["numero"], rps["serie"])
    )


async def _persistir_nota(
    sessao: AsyncSession,
    tenant: Tenant,
    lote: NfseLoteMunicipal,
    fatura: Invoice,
    item: dict[str, Any],
    *,
    nota: NfseRetornada,
    retorno: RetornoAbrasf,
) -> None:
    """`autorizada`, documento e webhook da nota do item, com o protocolo do lote e o envio assinado."""
    await _persistir(
        sessao,
        tenant,
        fatura,
        referencia=_referencia(lote, item),
        nfse=nota,
        retorno=replace(retorno, protocolo=lote.protocolo),
        xml_enviado=None if lote.xml_enviado is None else lote.xml_enviado.encode("utf-8"),
        ambiente=lote.ambiente,
    )


async def _autorizar_itens(
    sessao: AsyncSession,
    tenant: Tenant,
    lote: NfseLoteMunicipal,
    faturas: Sequence[Invoice],
    retorno: RetornoAbrasf,
) -> None:
    """Uma nota por item ainda `PROCESSANDO`, achada pelo RPS no retorno; o lote fica `PROCESSADO`.

    Item já concluído (pela reconciliação da fatura) não ganha segundo documento.
    """
    for item, fatura in zip(lote.itens, faturas, strict=True):
        if fatura.status is not StatusFatura.PROCESSANDO:
            continue
        await _persistir_nota(
            sessao, tenant, lote, fatura, item, nota=_nota_do_item(retorno, item), retorno=retorno
        )
    lote.status = StatusLoteMunicipal.PROCESSADO
    lote.mensagem = None


async def _eventos_ambiguos(
    sessao: AsyncSession,
    lote: NfseLoteMunicipal,
    pendentes: Sequence[tuple[Invoice, dict[str, Any]]],
    *,
    codigo: str | None,
    mensagem: str | None,
) -> None:
    """`timeout_ambiguo` em cada fatura sem nota: o que a reconciliação da fatura usa para consultar o RPS."""
    erro = ErroSefin(
        TipoErroFiscal.AMBIGUO,
        "o município não confirmou o lote e a consulta não achou todas as notas",
        mensagens=[MensagemSefin(codigo=codigo, descricao=mensagem or "")],
    )
    for fatura, item in pendentes:
        await _registrar_evento(
            sessao,
            fatura,
            "timeout_ambiguo",
            status=erro.tipo.value,
            mensagem=str(erro),
            resposta=erro.as_dict(),
            requisicao={**_referencia(lote, item).como_dict(), "ambiente": lote.ambiente.value},
        )


async def _encerrar_sem_envio(sessao: AsyncSession, lote: NfseLoteMunicipal, mensagem: str) -> None:
    """Nada saiu: lote e faturas se encerram com o motivo, em vez de ficarem em dúvida à espera de consulta.

    Confirma aqui: a intenção já está no banco, e o rollback de quem trata o erro a deixaria em voo. O que outra
    requisição resolveu enquanto isso fica como está.
    """
    lote = await _reler(sessao, lote)
    if lote.status is StatusLoteMunicipal.ENVIANDO:
        lote.status = StatusLoteMunicipal.REJEITADO
        lote.mensagem = f"nada foi enviado ao município: {mensagem}"
        for item, fatura in zip(lote.itens, await _faturas(sessao, lote), strict=True):
            if fatura.status is StatusFatura.PROCESSANDO:
                await _registrar_evento(
                    sessao,
                    fatura,
                    "erro_local",
                    mensagem=f"{mensagem}; {RPS_SEM_USO}",
                    requisicao=_referencia(lote, item).como_dict(),
                )
                fatura.status = StatusFatura.ERRO
                fatura.erro = mensagem
    await sessao.commit()


async def _consultar_por_rps(
    lote: NfseLoteMunicipal,
    faturas: Sequence[Invoice],
    driver: DriverAbrasf204,
    *,
    locais: tuple[type[Exception], ...] = (),
) -> dict[uuid.UUID, ResultadoDriver]:
    """`ConsultarNfsePorRps` de cada RPS ainda `PROCESSANDO`. Só rede: nada é gravado nem travado aqui.

    Logo depois do envio, `locais` fica vazio: o pedido já saiu, e consulta que falha só deixa o desfecho em dúvida.
    """
    return {
        fatura.id: await chamar_sem_excecao(
            driver.consultar_nfse_por_rps(_identificacao(item), _prestador(lote)), locais=locais
        )
        for item, fatura in zip(lote.itens, faturas, strict=True)
        if fatura.status is StatusFatura.PROCESSANDO
    }


async def _concluir_por_rps(
    sessao: AsyncSession,
    tenant: Tenant,
    lote: NfseLoteMunicipal,
    faturas: Sequence[Invoice],
    consultas: dict[uuid.UUID, ResultadoDriver],
) -> list[tuple[Invoice, dict[str, Any]]]:
    """Persiste, com lote e faturas já relidos e travados, o que as consultas por RPS mostraram.

    Só mexe em fatura consultada e ainda `PROCESSANDO`. Devolve os itens sem nota. O lote vira `PROCESSADO`
    quando nenhum sobra, senão `AMBIGUO`.
    """
    pendentes: list[tuple[Invoice, dict[str, Any]]] = []
    for item, fatura in zip(lote.itens, faturas, strict=True):
        if fatura.id not in consultas or fatura.status is not StatusFatura.PROCESSANDO:
            continue
        consulta = consultas[fatura.id]
        nota = _nota_do_rps(consulta)
        if nota is None:
            pendentes.append((fatura, item))
            continue
        await _persistir_nota(
            sessao, tenant, lote, fatura, item, nota=nota, retorno=_retorno(consulta)
        )
    lote.status = StatusLoteMunicipal.AMBIGUO if pendentes else StatusLoteMunicipal.PROCESSADO
    if not pendentes:
        lote.mensagem = None
    return pendentes


# ---------------------------------------------------------------------------------------------
# Envio
# ---------------------------------------------------------------------------------------------
async def enviar(
    sessao: AsyncSession,
    tenant: Tenant,
    dados: LoteRpsIn,
    *,
    chave: str,
    settings: Settings,
    transporte: TransporteSoapAbrasf,
    chaves: Sequence[str] | None = None,
) -> NfseLoteMunicipal:
    """`RecepcionarLoteRps` do lote inteiro: prepara, numera, assina, valida, envia e persiste.

    Levanta `ErroDeEmissao` (e as exceções do preflight de `servico.emitir`) para o que impede o envio; o
    chamador desfaz a transação inteira, então nada fica gravado nem numerado. `chaves` são as das faturas, na ordem
    dos itens (as do contrato v2); sem elas, a do lote com a posição.
    """
    lote_id = uuid.uuid4()
    config = await _config_do_tenant(sessao, tenant.id, dados.ambiente, dados.municipio_ibge)
    agora = datetime.now(FUSO_BR)
    chaves = chaves or [f"lote-{lote_id}-{i}" for i in range(len(dados.itens))]
    faturas = [_fatura(tenant, dados, i, c, agora.date()) for i, c in enumerate(chaves)]
    competencias = []
    regimes_dos_itens = []
    for numero, fatura in enumerate(faturas, start=1):
        try:
            competencia = data_da_competencia(fatura, agora.date())
            competencias.append(competencia)
            # O regime na competência de cada item, como na emissão unitária: decide a rota e o `OptanteSimplesNacional`.
            regimes_dos_itens.append(_regime(fatura, config, competencia, agora.date()))
        except ErroDeEmissao as exc:
            raise ErroDeEmissao(f"item {numero}: {exc}") from exc

    decisoes = [
        decidir_rota(
            aderente_emissor_nacional=config.aderente_emissor_nacional,
            aderente_confirmado=config.aderente_confirmado_em is not None,
            simples_nacional=regime.simples_nacional,
            optante_mei=regime.optante_mei,
            competencia=fatura.competencia,
            ambiente=str(config.ambiente),
        )
        for fatura, regime in zip(faturas, regimes_dos_itens, strict=True)
    ]
    for numero, decisao in enumerate(decisoes, start=1):
        if decisao.rota != "municipal":
            raise ErroDeEmissao(
                f"item {numero}: o lote ABRASF só atende a rota municipal ({decisao.motivo})"
            )
    # Produção é flag desligada por padrão (E9), como na emissão unitária: antes do município, do certificado e do
    # número.
    exigir_producao_habilitada(tenant, modelo=MODELO_NFSE_MUNICIPAL, ambiente=config.ambiente)
    emissor = await emissao_municipal.resolver(
        sessao, tenant=tenant, config=config, decisao=decisoes[0], settings=settings
    )

    registro_cert = await certificados.ativo(sessao, tenant.id)
    if registro_cert is None:
        raise CertificadoAusente(
            "nenhum certificado A1 ativo. Envie o .pfx em POST /v1/me/certificados."
        )
    certificado = await certificados.abrir_para_uso(
        sessao, registro_cert, operacao="emissao", settings=settings
    )
    prestador_cnpj = (config.cnpj_prestador or "").strip() or certificado.cnpj or ""
    if normalizar_cnpj(prestador_cnpj) != normalizar_cnpj(certificado.cnpj):
        raise RepresentacaoNaoAutorizada(
            "rota municipal ABRASF: o certificado não é do prestador e o padrão 2.04 não prevê "
            "procuração",
            situacao="MUNICIPAL_SEM_PROCURACAO",
        )

    rascunhos = []
    for numero, (fatura, competencia, regime) in enumerate(
        zip(faturas, competencias, regimes_dos_itens, strict=True), start=1
    ):
        try:
            rascunhos.append(
                emissao_municipal.preparar(
                    fatura,
                    config,
                    emissor=emissor,
                    prestador_cnpj=prestador_cnpj,
                    agora=agora,
                    competencia=competencia,
                    regime=regime,
                )
            )
        except ErroDeEmissao as exc:
            raise ErroDeEmissao(f"item {numero}: {exc}") from exc

    sessao.add_all(faturas)
    await sessao.flush()
    for fatura in faturas:
        await registrar_laudo(sessao, tenant, fatura, municipio_ibge=dados.municipio_ibge)
    numeros = [await _reservar_numero_dps_no_banco(sessao, config) for _ in faturas]
    rps = tuple(
        emissao_municipal.numerar(rascunho, numero)
        for rascunho, numero in zip(rascunhos, numeros, strict=True)
    )
    prestador = rps[0].prestador
    driver = emissor.montar_driver(transporte=transporte, certificado=certificado)
    try:
        preparado = driver.preparar_lote(
            Lote(id_lote=f"lote{numeros[0]}", numero_lote=numeros[0], prestador=prestador, rps=rps),
            sincrono=dados.sincrono,
        )
    except (ErroLeiauteAbrasf, ErroAssinaturaAbrasf) as exc:
        raise ErroDeEmissao(str(exc)) from exc
    lote = NfseLoteMunicipal(
        id=lote_id,
        tenant_id=tenant.id,
        idempotency_key=chave,
        codigo_ibge=config.municipio_ibge,
        ambiente=config.ambiente,
        numero_lote=numeros[0],
        status=StatusLoteMunicipal.ENVIANDO,
        itens=[
            {
                "invoice_id": str(fatura.id),
                "rps": {
                    "numero": r.identificacao.numero,
                    "serie": r.identificacao.serie,
                    "tipo": int(r.identificacao.tipo),
                },
            }
            for fatura, r in zip(faturas, rps, strict=True)
        ],
        payload=dados.model_dump(mode="json"),
        prestador={
            "cnpj": prestador.cpf_cnpj.cnpj,
            "inscricao_municipal": prestador.inscricao_municipal,
        },
        xml_enviado=preparado.xml.decode("utf-8"),
    )
    sessao.add(lote)
    for item, fatura in zip(lote.itens, faturas, strict=True):
        fatura.status = StatusFatura.PROCESSANDO
        await _registrar_evento(
            sessao,
            fatura,
            "envio_iniciado",
            status="enviando",
            mensagem=f"lote {lote.numero_lote}: intenção gravada antes do envio ao município",
            requisicao={
                **_referencia(lote, item).como_dict(),
                "ambiente": lote.ambiente.value,
                "lote_id": str(lote.id),
                "numero_lote": lote.numero_lote,
            },
        )
    # Commit ANTES da rede (como a NF-e): se o envio for interrompido (cancelamento, queda do processo), o
    # lote com o XML e o número já existe e a consulta resolve antes de qualquer reenvio. Sem isto, o
    # rollback apagaria a intenção enquanto o município pode ter recebido o lote.
    await sessao.commit()

    try:
        resultado = await chamar_sem_excecao(driver.transmitir(preparado), locais=FALHAS_DO_A1)
    except FALHAS_DO_A1 as exc:
        await _encerrar_sem_envio(sessao, lote, str(exc))
        raise
    # Desfecho ambíguo: sem protocolo legível o município pode ter recebido o lote. Perguntar por RPS ainda sem
    # trava nenhuma: trava não atravessa a rede.
    ambiguo = not resultado.sucesso and not _rejeitado(resultado)
    consultas = await _consultar_por_rps(lote, faturas, driver) if ambiguo else {}

    # Releitura com trava DEPOIS da rede (lote, depois as faturas: a mesma ordem da consulta): enquanto a
    # resposta não chegava, a consulta do lote ou a reconciliação de uma fatura pode ter concluído o que esta
    # resposta atrasada sobrescreveria.
    lote = await _reler(sessao, lote)
    faturas = await _faturas(sessao, lote)
    definitiva = resultado.sucesso or _rejeitado(resultado)
    if lote.status not in (_RESOLVIVEIS_PELA_RESPOSTA if definitiva else _RESOLVIVEIS_PELA_AMBIGUA):
        logger.warning(
            "lote_municipal_resposta_atrasada",
            extra={"lote_id": str(lote.id), "status": lote.status.value},
        )
        return lote

    if resultado.sucesso and dados.sincrono:
        # O município devolveu as notas na própria chamada: conferidas pelo driver contra os RPS enviados.
        lote.protocolo = resultado.protocolo
        await _autorizar_itens(sessao, tenant, lote, faturas, _retorno(resultado))
    elif resultado.sucesso:
        lote.status = StatusLoteMunicipal.ENVIADO
        lote.protocolo = resultado.protocolo
        lote.mensagem = None
        for item, fatura in zip(lote.itens, faturas, strict=True):
            if fatura.status is not StatusFatura.PROCESSANDO:
                continue
            await _registrar_evento(
                sessao,
                fatura,
                "lote_recepcionado",
                status="recebido",
                mensagem=f"lote {lote.numero_lote}, protocolo {lote.protocolo}",
                requisicao={
                    **_referencia(lote, item).como_dict(),
                    "lote_id": str(lote.id),
                    "protocolo": lote.protocolo,
                    "numero_lote": lote.numero_lote,
                },
            )
    elif _rejeitado(resultado):
        lote.mensagem = resultado.mensagem
        await _rejeitar(sessao, lote, faturas, _retorno(resultado).erros)
    else:
        lote.mensagem = resultado.mensagem
        pendentes = await _concluir_por_rps(sessao, tenant, lote, faturas, consultas)
        await _eventos_ambiguos(
            sessao, lote, pendentes, codigo=resultado.codigo, mensagem=resultado.mensagem
        )
    await sessao.flush()
    logger.info(
        "lote_municipal_enviado",
        extra={"lote_id": str(lote.id), "status": lote.status.value, "itens": len(faturas)},
    )
    return lote


# ---------------------------------------------------------------------------------------------
# Consulta
# ---------------------------------------------------------------------------------------------
async def consultar(
    sessao: AsyncSession,
    tenant: Tenant,
    lote: NfseLoteMunicipal,
    *,
    transporte: TransporteSoapAbrasf,
    settings: Settings,
) -> NfseLoteMunicipal:
    """Pergunta ao município **onde o lote foi enviado** (pelo registro) e conclui o que ele já processou.

    `ENVIADO` usa `ConsultarLoteRps` com o protocolo; `AMBIGUO`, sem protocolo, usa `ConsultarNfsePorRps`.
    Lote concluído (`PROCESSADO`/`REJEITADO`) devolve o estado gravado, sem transmitir.
    """
    if lote.status in (StatusLoteMunicipal.PROCESSADO, StatusLoteMunicipal.REJEITADO):
        return lote
    lido = lote.status
    faturas = await _faturas(sessao, lote, travar=False)
    emissor = await emissor_do_registro(
        sessao,
        codigo_ibge=lote.codigo_ibge,
        ambiente=lote.ambiente.value,
        tenant_id=tenant.id,
        cofre=obter_cofre(settings),
        credencial_suportada=emissao_municipal.CREDENCIAL_SUPORTADA,
    )
    driver = emissor.montar_driver(transporte=transporte)

    # A rede primeiro, sem trava; depois lote e faturas relidos com trava. Quem mudou o lote enquanto o
    # município respondia (outra consulta, a reconciliação de um item) ganha: o estado gravado volta como está.
    sem_protocolo = lido in (StatusLoteMunicipal.ENVIANDO, StatusLoteMunicipal.AMBIGUO)
    if sem_protocolo:
        # Sem protocolo: o envio foi interrompido antes da resposta (ou a resposta foi ilegível).
        consultas = await _consultar_por_rps(lote, faturas, driver, locais=FALHAS_DO_A1)
    else:
        resultado = await chamar_sem_excecao(
            driver.consultar_lote(
                lote.protocolo or "", _prestador(lote), rps=[_identificacao(i) for i in lote.itens]
            ),
            locais=FALHAS_DO_A1,
        )
    lote = await _reler(sessao, lote)
    faturas = await _faturas(sessao, lote)
    if lote.status is not lido:
        return lote

    if sem_protocolo:
        era_enviando = lido is StatusLoteMunicipal.ENVIANDO
        lote.mensagem = MENSAGEM_ENVIO_INTERROMPIDO if era_enviando else lote.mensagem
        pendentes = await _concluir_por_rps(sessao, tenant, lote, faturas, consultas)
        if era_enviando:
            await _eventos_ambiguos(
                sessao, lote, pendentes, codigo=None, mensagem=MENSAGEM_ENVIO_INTERROMPIDO
            )
        return lote

    # Sem `retorno` o município não respondeu no leiaute (transporte ou XML inválido): nada a concluir.
    situacao = resultado.extras["retorno"].situacao_lote if "retorno" in resultado.extras else None
    if situacao is not None:
        lote.situacao_municipio = situacao.value
    if resultado.sucesso:
        await _autorizar_itens(sessao, tenant, lote, faturas, _retorno(resultado))
    elif situacao is SituacaoLote.PROCESSADO_COM_ERRO:
        lote.mensagem = resultado.mensagem
        await _rejeitar(sessao, lote, faturas, _retorno(resultado).erros)
    else:
        lote.mensagem = resultado.mensagem
    await sessao.flush()
    return lote
