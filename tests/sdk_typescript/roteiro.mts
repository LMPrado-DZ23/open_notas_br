/**
 * Roteiro do SDK TypeScript contra o motor de verdade (servidor local subido pelo teste, transporte da NFS-e
 * simulado): cria a empresa, configura, envia o certificado, emite, consulta, cancela, recebe erro com `codigo`
 * e confere a assinatura de um aviso de webhook feita pelo próprio motor.
 *
 * Entrada pelo ambiente (o teste Python preenche): `NOTASBR_URL`, `NOTASBR_PFX`, `NOTASBR_PFX_SENHA` e
 * `NOTASBR_WEBHOOK` (JSON com segredo, corpo em base64, cabeçalho e o instante da assinatura). Escreve no stdout
 * um JSON com o que cada passo devolveu; quem decide se passou é `tests/test_sdk_typescript_execucao.py`.
 */
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";

import { ClienteNotas, ErroApi } from "../../clients/typescript/src/index.ts";
import { AssinaturaInvalida, verificarWebhook } from "../../clients/typescript/src/webhook.ts";

function ambiente(nome: string): string {
  const valor = process.env[nome];
  if (!valor) {
    throw new Error(`variável ${nome} ausente`);
  }
  return valor;
}

const baseUrl = ambiente("NOTASBR_URL");
const resultado: Record<string, unknown> = {};

const anonimo = new ClienteNotas({ baseUrl });
const tenant = (await anonimo.criarTenant({
  slug: `sdk-ts-${randomUUID().slice(0, 8)}`,
  nome: "SDK TypeScript LTDA",
})) as unknown as { api_key: string };
const cliente = new ClienteNotas({ baseUrl, apiKey: tenant.api_key });

await cliente.salvarConfigFiscal({
  municipio_ibge: "5200258",
  uf: "GO",
  ambiente: "homologacao",
  codigo_tributacao_nacional: "010501",
  serie_dps: "1",
  aliquota_iss: 0.05,
  simples_nacional: false,
  regime_inicio: "2020-01-01",
  regime_tributario: 3,
});
const pfx = readFileSync(ambiente("NOTASBR_PFX"));
const certificado = await cliente.enviarCertificado(
  new Blob([pfx], { type: "application/x-pkcs12" }),
  ambiente("NOTASBR_PFX_SENHA"),
  "a1",
);
resultado.certificado = Boolean((certificado as unknown as { id?: string }).id);

const pedido = {
  valor: 10,
  descricao: "Servico emitido pelo SDK TypeScript",
  competencia: "2026-11",
  data_competencia: "2026-11-28",
  municipio_ibge: "5200258",
  idempotency_key: `sdk-ts-${randomUUID()}`,
};
const emitida = (await cliente.emitirNfse(pedido)) as Record<string, unknown>;
const repetida = (await cliente.emitirNfse(pedido)) as Record<string, unknown>;
resultado.emitir = {
  invoice_id: emitida.invoice_id,
  status: emitida.status,
  repetida_mesmo_id: repetida.invoice_id === emitida.invoice_id,
  repetida_ja_existia: repetida.ja_existia,
};

const invoiceId = String(emitida.invoice_id);
const consultada = (await cliente.obterEmissao(invoiceId)) as Record<string, unknown>;
const pelaRota = (await cliente.rotas.getV1EmissoesPorInvoiceId(invoiceId)) as Record<string, unknown>;
resultado.consultar = {
  invoice_id: consultada.invoice_id,
  status: consultada.status,
  rota_gerada_igual: pelaRota.invoice_id === consultada.invoice_id && pelaRota.status === consultada.status,
};

const cancelada = (await cliente.cancelarEmissao(invoiceId, {
  c_motivo: "1",
  x_motivo: "Erro na emissao do documento de teste",
})) as Record<string, unknown>;
const depois = (await cliente.obterEmissao(invoiceId)) as Record<string, unknown>;
resultado.cancelar = { resposta: cancelada.status ?? cancelada.situacao ?? null, status: depois.status };

try {
  await cliente.obterEmissao(randomUUID());
  resultado.erro = { lancou: false };
} catch (erro) {
  resultado.erro =
    erro instanceof ErroApi
      ? { lancou: true, status: erro.status, codigo: erro.codigo ?? null, retryable: erro.retryable }
      : { lancou: true, outro: String(erro) };
}

try {
  await new ClienteNotas({ baseUrl, apiKey: "nb_chave-que-nao-existe" }).obterConfigFiscal();
  resultado.erro_autenticacao = { lancou: false };
} catch (erro) {
  resultado.erro_autenticacao =
    erro instanceof ErroApi ? { lancou: true, status: erro.status } : { lancou: true };
}

const capacidades = (await cliente.rotas.getV2Capacidades()) as Record<string, unknown>;
resultado.capacidades_tem_modelos = Array.isArray(capacidades.modelos ?? capacidades.documentos);

const aviso = JSON.parse(readFileSync(ambiente("NOTASBR_WEBHOOK"), "utf8")) as {
  segredo: string;
  corpo_b64: string;
  cabecalho: string;
  agora: number;
};
const corpo = Buffer.from(aviso.corpo_b64, "base64");
verificarWebhook(aviso.segredo, corpo, aviso.cabecalho, { agora: aviso.agora });
let adulterado = "aceito";
try {
  verificarWebhook(aviso.segredo, Buffer.concat([corpo, Buffer.from(" ")]), aviso.cabecalho, {
    agora: aviso.agora,
  });
} catch (erro) {
  adulterado = erro instanceof AssinaturaInvalida ? "recusado" : String(erro);
}
resultado.webhook = { original: "aceito", adulterado };

process.stdout.write(JSON.stringify(resultado));
