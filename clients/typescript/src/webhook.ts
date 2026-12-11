/**
 * Verificação de webhook do open_notas_br, em Node sem dependência.
 *
 * O servidor envia:
 *
 *     X-Notasbr-Signature: t=<epoch>,v1=<hmac_sha256_hex>
 *     X-Notasbr-Event: nota.autorizada
 *     X-Notasbr-Delivery: <uuid>
 *
 * A mensagem assinada é `"{t}.{corpo}"`. O timestamp dentro da mensagem é o que impede replay: sem ele,
 * um corpo capturado continuaria válido para sempre. A janela aceita é **300 s** — maior que isso, é
 * replay ou relógio dessincronizado.
 */

import { createHmac, timingSafeEqual } from "node:crypto";

export const CABECALHO_ASSINATURA = "X-Notasbr-Signature";
export const JANELA_PADRAO_SEGUNDOS = 300;

export class AssinaturaInvalida extends Error {
  constructor(mensagem: string) {
    super(mensagem);
    this.name = "AssinaturaInvalida";
  }
}

export function assinar(segredo: string | Buffer, corpo: Buffer, timestamp: number): string {
  return createHmac("sha256", segredo).update(`${timestamp}.`).update(corpo).digest("hex");
}

export interface OpcoesVerificacao {
  /** Relógio injetável (epoch em segundos). */
  agora?: number;
  toleranciaSegundos?: number;
}

/**
 * Valida o cabeçalho e o corpo. Lança `AssinaturaInvalida` sem detalhar o segredo.
 */
export function verificarWebhook(
  segredo: string | Buffer,
  corpo: Buffer,
  cabecalho: string | null | undefined,
  opcoes: OpcoesVerificacao = {},
): void {
  const partes = new Map<string, string>();
  // Na rotação do segredo o cabeçalho traz um `v1` por segredo válido: vale qualquer um.
  const assinaturas: string[] = [];
  for (const item of (cabecalho ?? "").split(",")) {
    const indice = item.indexOf("=");
    if (indice > 0) {
      const chave = item.slice(0, indice).trim();
      const valor = item.slice(indice + 1).trim();
      partes.set(chave, valor);
      if (chave === "v1") {
        assinaturas.push(valor);
      }
    }
  }

  const t = partes.get("t");
  if (!t || assinaturas.length === 0) {
    throw new AssinaturaInvalida("cabeçalho sem `t` ou `v1`");
  }

  const momento = Number.parseInt(t, 10);
  if (!Number.isFinite(momento)) {
    throw new AssinaturaInvalida("timestamp não é inteiro");
  }

  const agora = opcoes.agora ?? Math.floor(Date.now() / 1000);
  const tolerancia = opcoes.toleranciaSegundos ?? JANELA_PADRAO_SEGUNDOS;
  if (Math.abs(agora - momento) > tolerancia) {
    throw new AssinaturaInvalida(
      `fora da janela de ${tolerancia}s (t=${momento}, agora=${agora}) — possível replay`,
    );
  }

  const esperada = Buffer.from(assinar(segredo, corpo, momento), "utf8");
  // `timingSafeEqual` exige o mesmo tamanho; tamanho diferente já é inválido.
  const confere = assinaturas.some((v1) => {
    const recebida = Buffer.from(v1, "utf8");
    return esperada.length === recebida.length && timingSafeEqual(esperada, recebida);
  });
  if (!confere) {
    throw new AssinaturaInvalida("HMAC não confere");
  }
}
