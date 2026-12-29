"""Ciclo de vida do certificado A1 do tenant.

Regras que este módulo garante:

1. **Um certificado ativo por tenant.** Assinar com dois certificados ambíguos é
   convite a erro; ao ativar um novo, o anterior é desativado.
2. **Fingerprint é único por tenant.** Reenviar o mesmo arquivo é 409, não duplicata.
3. **O PFX em claro nunca sai deste módulo.** O que trafega para cima são metadados.
4. **Certificado expirado é aceito no upload, mas sinalizado.** Recusar não
   ajudaria — o usuário precisa ver o motivo, não um erro genérico.
5. **Cadeia ICP-Brasil e revogação conferidas no envio e antes de cada uso** (`conferencia.py`, ADR 0040).
   Certificado guardado antes desta regra não tem marca no banco: a primeira abertura para uso depois da
   implantação o confere, e dali em diante ele segue a mesma política de um recém-enviado.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import conferencia as conferencia_icp
from app.certificates.cofre import (
    CertificadoA1,
    ErroCertificado,
    abrir_pfx,
    selar_pfx,
)
from app.certificates.revogacao import SituacaoRevogacao
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro
from app.core.config import Settings, get_settings
from app.core.idempotencia import travar
from app.db.models.tenant import TenantCertificate
from app.db.trilha import transacao_da_trilha

logger = logging.getLogger(__name__)

#: A conferência que o próprio motor faz ao usar o certificado: não é ato de quem chama.
ATOR_DO_COFRE = "sistema:cofre"


class ErroDeCertificadoDeTenant(Exception):
    """Base dos erros de domínio do cofre por tenant."""


class CertificadoDuplicado(ErroDeCertificadoDeTenant):
    """O tenant já tem certificado com esta fingerprint."""


class CertificadoNaoEncontrado(ErroDeCertificadoDeTenant):
    """Não existe certificado com este id para este tenant."""


class CertificadoAmbiguo(ErroDeCertificadoDeTenant):
    """Há mais de um certificado ativo: assinar sem saber qual é assinar às cegas (§80)."""


async def registrar(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    apelido: str,
    pfx: bytes,
    senha: str | None = None,
    settings: Settings | None = None,
    ator: str = ATOR_DO_COFRE,
    antes_de_gravar: Callable[[], Awaitable[object]] | None = None,
) -> TenantCertificate:
    """Abre, valida e guarda o certificado selado. Devolve o registro persistido. `ator`: quem enviou, para a trilha.

    `antes_de_gravar` roda depois da conferência, que consulta a rede: é onde a rota reconfere a credencial.
    """
    conf = settings or get_settings()

    certificado = CertificadoA1.de_pfx(pfx, senha)
    # Antes de qualquer escrita: certificado fora da ICP-Brasil ou revogado não chega a ser guardado.
    resultado, _ = await conferencia_icp.conferir(certificado, conf=conf, usar_cache=False)
    if antes_de_gravar is not None:
        await antes_de_gravar()

    # Dois uploads do mesmo A1 ao mesmo tempo não veem a linha um do outro (READ COMMITTED) e
    # colidem na unicidade da fingerprint — 500 em vez do 409 de duplicado. Serializa pelo par
    # (tenant, fingerprint) antes de consultar; a trava é liberada no commit/rollback.
    await travar(sessao, tenant_id, f"certificado:{certificado.fingerprint_sha256}")

    existente = await por_fingerprint(sessao, tenant_id, certificado.fingerprint_sha256)
    if existente is not None:
        raise CertificadoDuplicado(
            f"este certificado já está cadastrado para o tenant (apelido {existente.apelido!r})"
        )

    # Só um ativo por vez: o anterior sai de cena na mesma transação.
    await sessao.execute(
        update(TenantCertificate)
        .where(TenantCertificate.tenant_id == tenant_id, TenantCertificate.ativo.is_(True))
        .values(ativo=False)
    )

    envelope = selar_pfx(
        pfx,
        tenant_id=tenant_id,
        chave=conf.master_key(),
        senha=senha.encode("utf-8") if senha else None,
    )

    registro = TenantCertificate(
        tenant_id=tenant_id,
        apelido=apelido.strip()[:100],
        cnpj=certificado.cnpj,
        subject_cn=certificado.razao_social,
        emissor=certificado.emissor,
        numero_serie=certificado.numero_serie,
        valido_de=certificado.valido_de,
        valido_ate=certificado.valido_ate,
        fingerprint_sha256=certificado.fingerprint_sha256,
        pfx_selado=envelope,
        senha_selada=None,
        ativo=True,
    )
    sessao.add(registro)
    await sessao.flush()
    await _registrar_conferencia(sessao, registro, resultado, momento="envio", ator=ator)

    if certificado.expirado:
        logger.warning(
            "certificado_expirado_cadastrado",
            extra={"tenant_id": str(tenant_id), "valido_ate": certificado.valido_ate.isoformat()},
        )
    if certificado.dias_restantes <= 30 and not certificado.expirado:
        logger.warning(
            "certificado_perto_de_expirar",
            extra={"tenant_id": str(tenant_id), "dias_restantes": certificado.dias_restantes},
        )

    return registro


async def _registrar_conferencia(
    sessao: AsyncSession,
    registro: TenantCertificate,
    resultado: conferencia_icp.Conferencia,
    *,
    momento: str,
    ator: str = ATOR_DO_COFRE,
) -> None:
    """Trilha da conferência. No envio, sempre; no uso, só quando a revogação ficou indeterminada.

    Indeterminada é o caso em que o certificado segue sem prova de que não foi revogado: o aviso vai para o log e o
    fato para a auditoria, para não passar em silêncio.
    """
    indeterminada = resultado.revogacao is SituacaoRevogacao.INDETERMINADA
    if indeterminada:
        logger.warning(
            "certificado_revogacao_indeterminada",
            extra={
                "tenant_id": str(registro.tenant_id),
                "certificado_id": str(registro.id),
                "momento": momento,
                "motivo": resultado.motivo,
            },
        )
    if resultado.raiz_sintetica:
        logger.warning("certificado_com_raiz_sintetica", extra={"certificado_id": str(registro.id)})
    if momento == "uso" and not indeterminada:
        return
    campos: dict[str, Any] = {
        "acao": f"certificado.conferencia_{momento}",
        "recurso_tipo": "certificado",
        "recurso_id": str(registro.id),
        "tenant_id": registro.tenant_id,
        "ator": ator,
        "resultado": str(resultado.revogacao),
        "detalhe": {"motivo": resultado.motivo},
    }
    if momento == "uso":
        # O uso é seguido de assinatura e transmissão com a transação da operação aberta: o fato (a revogação ficou
        # indeterminada) vai para a trilha em transação própria, sem segurar a cadeia do tenant durante a rede. Vale
        # mesmo que a operação desfaça: a conferência aconteceu.
        await auditoria.registrar_a_parte(sessao, **campos)
        return
    await auditoria.registrar(sessao, **campos)


async def por_fingerprint(
    sessao: AsyncSession, tenant_id: uuid.UUID, fingerprint: str
) -> TenantCertificate | None:
    resultado = await sessao.execute(
        select(TenantCertificate).where(
            TenantCertificate.tenant_id == tenant_id,
            TenantCertificate.fingerprint_sha256 == fingerprint,
        )
    )
    return resultado.scalar_one_or_none()


async def listar(sessao: AsyncSession, tenant_id: uuid.UUID) -> Sequence[TenantCertificate]:
    resultado = await sessao.execute(
        select(TenantCertificate)
        .where(TenantCertificate.tenant_id == tenant_id)
        .order_by(TenantCertificate.created_at.desc())
    )
    return resultado.scalars().all()


async def ativo(sessao: AsyncSession, tenant_id: uuid.UUID) -> TenantCertificate | None:
    """Certificado ativo do tenant, se houver **exatamente um**.

    Antes devolvia `.first()`. Com dois certificados ativos — estado possível porque o banco não tem
    índice único para isso e porque a ativação pode correr com um upload — a emissão escolhia um ao
    acaso e **assinava com o certificado errado**. Não há como detectar isso depois: a nota sai
    autorizada com o titular errado.

    Agora, mais de um ativo é ambiguidade declarada: `CertificadoAmbiguo`. O operador resolve com
    `POST /v1/me/certificados/{id}/ativar`, que desativa os demais (§80).
    """
    resultado = await sessao.execute(
        select(TenantCertificate).where(
            TenantCertificate.tenant_id == tenant_id,
            TenantCertificate.ativo.is_(True),
        )
    )
    registros = list(resultado.scalars().all())
    if not registros:
        return None
    if len(registros) == 1:
        return registros[0]
    raise CertificadoAmbiguo(
        "há mais de um certificado ativo para este tenant: "
        + ", ".join(f"{r.apelido} (id={r.id}, cnpj={r.cnpj or chr(63)})" for r in registros[:5])
        + ". Ative apenas um em POST /v1/me/certificados/{id}/ativar."
    )


async def por_id(
    sessao: AsyncSession, tenant_id: uuid.UUID, certificado_id: uuid.UUID
) -> TenantCertificate:
    resultado = await sessao.execute(
        select(TenantCertificate).where(
            TenantCertificate.tenant_id == tenant_id,
            TenantCertificate.id == certificado_id,
        )
    )
    registro = resultado.scalar_one_or_none()
    if registro is None:
        raise CertificadoNaoEncontrado(f"certificado {certificado_id} não encontrado")
    return registro


async def ativar(
    sessao: AsyncSession, tenant_id: uuid.UUID, certificado_id: uuid.UUID
) -> TenantCertificate:
    registro = await por_id(sessao, tenant_id, certificado_id)
    await sessao.execute(
        update(TenantCertificate)
        .where(TenantCertificate.tenant_id == tenant_id, TenantCertificate.ativo.is_(True))
        .values(ativo=False)
    )
    registro.ativo = True
    await sessao.flush()
    return registro


def _sobrescrever_envelope(registro: TenantCertificate) -> None:
    """Sobrescreve o envelope antes de apagar a linha.

    Excluir só a linha deixa o ciphertext em páginas antigas da tabela e no WAL. Sobrescrever não
    torna o dado irrecuperável de um dump — **nada** em software resolve isso —, mas evita que a
    remoção de um certificado continue legível por consulta a páginas mortas com ferramenta trivial.

    O conteúdo é aleatório do **mesmo tamanho**: manter o tamanho evita registrar na própria linha
    quanto media o segredo, e bytes aleatórios não têm cabeçalho que confunda o parser de envelope.
    """
    import secrets

    if registro.pfx_selado:
        registro.pfx_selado = secrets.token_bytes(len(registro.pfx_selado))
    if registro.senha_selada:
        registro.senha_selada = secrets.token_bytes(len(registro.senha_selada))


async def remover(sessao: AsyncSession, tenant_id: uuid.UUID, certificado_id: uuid.UUID) -> None:
    """Remove o certificado: sobrescreve o envelope e então apaga a linha."""
    registro = await por_id(sessao, tenant_id, certificado_id)
    _sobrescrever_envelope(registro)
    await sessao.flush()
    await sessao.delete(registro)
    await sessao.flush()


async def remover_todos(sessao: AsyncSession, tenant_id: uuid.UUID) -> int:
    """Apaga todos os certificados do tenant (uso em exclusão de conta).

    Sobrescreve cada envelope antes de apagar, mesmo critério de `remover`.
    """
    registros = await listar(sessao, tenant_id)
    for registro in registros:
        _sobrescrever_envelope(registro)
    await sessao.flush()
    for registro in registros:
        await sessao.delete(registro)
    await sessao.flush()
    return len(registros)


def abrir_em_memoria(
    registro: TenantCertificate, *, settings: Settings | None = None
) -> CertificadoA1:
    """Descriptografa e abre o certificado, **apenas em memória**.

    Chamado no momento da assinatura. O objeto devolvido carrega chave privada em
    claro: não logar, não serializar, não guardar em cache além do necessário.
    """
    conf = settings or get_settings()
    pfx, senha = abrir_pfx(
        registro.pfx_selado,
        tenant_id=registro.tenant_id,
        chave=conf.master_key(),
        tem_senha=True,
    )
    return CertificadoA1.de_pfx(pfx, senha)


async def registrar_uso(
    sessao: AsyncSession,
    registro: TenantCertificate,
    *,
    operacao: str,
    ambiente: str | None = None,
    sucesso: bool = True,
    erro_tipo: str | None = None,
    a_parte: bool = False,
) -> None:
    """Grava uma linha em `certificado_usos`.

    O uso com sucesso entra na transação de quem chama, que controla o commit. A falha (e o uso com `a_parte`) é
    confirmada em transação própria, com conexão do pool da trilha (`app/db/trilha.py`): a exceção que sobe desfaz a
    transação da requisição, e a linha de falha iria junto. A linha só referencia tenant e certificado, que nenhuma
    operação trava com `FOR UPDATE`: a segunda conexão não espera a primeira.

    Se a trilha não gravar: no sucesso, levanta `TRILHA_INDISPONIVEL` antes de o certificado ser entregue, e nada é
    transmitido sem registro; na falha, vai para o log e o erro original segue.

    Guarda operação, ambiente e o **tipo** da exceção. Nunca a mensagem: ela pode conter dado do
    cliente (CNPJ, município, caminho de arquivo) e a auditoria viraria um segundo vazamento.
    """
    from app.db.models.certificado_uso import CertificadoUso

    uso = CertificadoUso(
        tenant_id=registro.tenant_id,
        certificado_id=registro.id,
        operacao=operacao[:40],
        ambiente=(ambiente or None) and ambiente[:20],
        sucesso=sucesso,
        erro_tipo=(erro_tipo[:80] if erro_tipo else None),
    )
    if sucesso and not a_parte:
        sessao.add(uso)
        await sessao.flush()
        return
    try:
        async with transacao_da_trilha() as propria:
            propria.add(uso)
    except Exception as falha:
        if sucesso:
            raise
        # A abertura já falhou, e é esse o erro que o cliente precisa ver, seja qual for o da trilha. O log fica no
        # lugar da linha.
        logger.error(
            "certificado_uso_nao_registrado",
            extra={
                "tenant_id": str(registro.tenant_id),
                "certificado_id": str(registro.id),
                "operacao": operacao,
                "erro_tipo": erro_tipo,
                "falha_da_trilha": type(falha).__name__,
            },
        )


async def abrir_para_uso(
    sessao: AsyncSession,
    registro: TenantCertificate,
    *,
    operacao: str,
    ambiente: str | None = None,
    settings: Settings | None = None,
    uso_a_parte: bool = False,
) -> CertificadoA1:
    """Abre o certificado **e registra o uso**, inclusive quando a abertura falha.

    Por que registrar a falha: "chave-mestra trocada" e "envelope corrompido" só aparecem no momento
    do uso. Sem a linha de falha, o operador descobre por reclamação do cliente, não por auditoria.

    A linha de sucesso entra na mesma transação da operação fiscal: se a operação der rollback, o uso também
    desaparece — coerente, porque nada foi assinado. A de falha é confirmada à parte (`registrar_uso`), e a de sucesso
    também quando `uso_a_parte`: o certificado apresentado no mTLS foi usado mesmo que a requisição desfaça.
    """
    try:
        certificado = abrir_em_memoria(registro, settings=settings)
    except Exception as exc:
        await registrar_uso(
            sessao,
            registro,
            operacao=operacao,
            ambiente=ambiente,
            sucesso=False,
            erro_tipo=type(exc).__name__,
        )
        raise

    # Certificado vencido não assina: a SEFAZ recusaria depois, com mensagem que não aponta a causa, e
    # o lojista perderia a viagem. Falha aqui, com a data na mensagem e o caminho de renovação.
    if certificado.expirado:
        await registrar_uso(
            sessao,
            registro,
            operacao=operacao,
            ambiente=ambiente,
            sucesso=False,
            erro_tipo="CertificadoExpirado",
        )
        raise ErroCertificado(
            f"o certificado A1 deste tenant venceu em "
            f"{certificado.valido_ate:%d/%m/%Y} e não pode assinar; "
            "envie um certificado novo em POST /v1/me/certificados",
            codigo=str(CodigoErro.CERTIFICADO_VENCIDO),
        )

    # Cadeia e revogação antes de assinar (ADR 0040). Recusa vira uso com falha, como a abertura que falha.
    try:
        resultado, executada = await conferencia_icp.conferir(
            certificado, conf=settings or get_settings()
        )
    except Exception as exc:
        await registrar_uso(
            sessao,
            registro,
            operacao=operacao,
            ambiente=ambiente,
            sucesso=False,
            erro_tipo=type(exc).__name__,
        )
        raise
    if executada:
        await _registrar_conferencia(sessao, registro, resultado, momento="uso")

    await registrar_uso(sessao, registro, operacao=operacao, ambiente=ambiente, a_parte=uso_a_parte)
    return certificado
