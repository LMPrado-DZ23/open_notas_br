/**
 * Executa no Node cada método gerado de `ClienteNotas.rotas` contra um `fetch` gravador e confere o verbo e o
 * caminho pedidos. Também passa pelos ramos do executor comum (consulta, JSON, formulário, `Idempotency-Key`,
 * resposta JSON, texto, binária, 204 e erro com `codigo`).
 *
 * Chamado por `tests/test_sdk_typescript_execucao.py`, que passa no argumento o JSON das operações públicas do
 * contrato. Escreve no stdout um JSON com o resultado; quem decide se passou é o teste Python.
 */
import { readFileSync } from "node:fs";

import { ClienteNotas, ErroApi } from "../../clients/typescript/src/index.ts";

interface Operacao {
  nome_ts: string;
  metodo: string;
  caminho: string;
  parametros: string[];
  corpo: string | null;
  idempotencia: boolean;
}

interface Gravada {
  url: string;
  metodo: string;
  cabecalhos: Record<string, string>;
  corpo: unknown;
}

const operacoes = JSON.parse(readFileSync(process.argv[2] ?? "", "utf8")) as Operacao[];

let gravadas: Gravada[] = [];
let proxima: () => Response = () => Response.json({});

const fetchGravador = (async (url: string | URL | Request, init?: RequestInit) => {
  gravadas.push({
    url: String(url),
    metodo: init?.method ?? "GET",
    cabecalhos: (init?.headers ?? {}) as Record<string, string>,
    corpo: init?.body,
  });
  return proxima();
}) as typeof fetch;

const cliente = new ClienteNotas({
  baseUrl: "https://api.exemplo.com/",
  apiKey: "chave",
  fetch: fetchGravador,
});
const rotas = cliente.rotas as unknown as Record<
  string,
  (...argumentos: unknown[]) => Promise<unknown>
>;

const falhas: string[] = [];

for (const op of operacoes) {
  gravadas = [];
  proxima = () => Response.json({ ok: true });
  const metodo = rotas[op.nome_ts];
  if (typeof metodo !== "function") {
    falhas.push(`${op.metodo} ${op.caminho}: método ${op.nome_ts} ausente`);
    continue;
  }
  const valores = op.parametros.map((nome) => `v/${nome}?#`);
  const opcoes: Record<string, unknown> = { consulta: { limite: 1, vazio: undefined } };
  if (op.corpo === "json") {
    opcoes.corpo = { a: 1 };
  }
  if (op.corpo === "formulario") {
    opcoes.formulario = { campo: "x" };
  }
  if (op.idempotencia) {
    opcoes.idempotencyKey = "chave-1";
  }
  const resultado = await metodo.call(rotas, ...valores, opcoes);
  const gravada = gravadas[0];
  let esperado = op.caminho;
  op.parametros.forEach((nome, i) => {
    esperado = esperado.replace(`{${nome}}`, encodeURIComponent(valores[i] ?? ""));
  });
  const url = new URL(gravada?.url ?? "http://x");
  const problemas = [
    gravadas.length === 1 ? null : `${gravadas.length} chamadas`,
    gravada?.metodo === op.metodo.toUpperCase() ? null : `verbo ${gravada?.metodo}`,
    url.pathname === esperado ? null : `caminho ${url.pathname} (esperado ${esperado})`,
    url.search === "?limite=1" ? null : `consulta ${url.search}`,
    gravada?.cabecalhos["X-API-Key"] === "chave" ? null : "sem X-API-Key",
    !op.idempotencia || gravada?.cabecalhos["Idempotency-Key"] === "chave-1"
      ? null
      : "sem Idempotency-Key",
    op.corpo !== "json" || gravada?.corpo === '{"a":1}' ? null : "corpo JSON",
    op.corpo !== "formulario" || gravada?.corpo instanceof FormData ? null : "formulário",
    JSON.stringify(resultado) === '{"ok":true}' ? null : `resultado ${JSON.stringify(resultado)}`,
  ].filter((p) => p !== null);
  if (problemas.length > 0) {
    falhas.push(`${op.metodo} ${op.caminho}: ${problemas.join("; ")}`);
  }
}

// Ramos do executor comum.
const ramos: Record<string, unknown> = {};

proxima = () => new Response(null, { status: 204 });
ramos.sem_conteudo = (await cliente.rotas.getVersion()) === undefined;

proxima = () => new Response("<r/>", { headers: { "content-type": "application/xml" } });
ramos.xml_texto = (await cliente.rotas.getV2RecebidosPorChaveXml("1".repeat(44))) === "<r/>";

proxima = () => new Response("# api", { headers: { "content-type": "text/markdown" } });
ramos.markdown_texto = (await cliente.rotas.getApiMd()) === "# api";

proxima = () =>
  new Response(new Uint8Array([37, 80, 68, 70]), { headers: { "content-type": "application/pdf" } });
const pdf = (await cliente.rotas.getV2RecebidosPorChavePdf("1".repeat(44))) as ArrayBuffer;
ramos.pdf_binario = new TextDecoder().decode(pdf) === "%PDF";

proxima = () =>
  Response.json(
    { status: 404, detail: "não achei", codigo: "RECURSO_NAO_ENCONTRADO", retryable: false },
    { status: 404 },
  );
try {
  await cliente.rotas.getV2VendasPorReferencia("x");
  ramos.erro_com_codigo = false;
} catch (erro) {
  ramos.erro_com_codigo =
    erro instanceof ErroApi && erro.status === 404 && erro.codigo === "RECURSO_NAO_ENCONTRADO";
}

proxima = () => new Response("falhou", { status: 502, statusText: "Bad Gateway" });
try {
  await cliente.rotas.getV2Capacidades();
  ramos.erro_sem_json = false;
} catch (erro) {
  ramos.erro_sem_json = erro instanceof ErroApi && erro.status === 502 && erro.retryable;
}

gravadas = [];
proxima = () => Response.json({});
await cliente.rotas.getV1Erros({ consulta: { origem: "SEFAZ", nulo: null }, cabecalhos: { Accept: "x" } });
ramos.consulta_e_cabecalho =
  gravadas[0]?.url === "https://api.exemplo.com/v1/erros?origem=SEFAZ" &&
  gravadas[0]?.cabecalhos.Accept === "x" &&
  gravadas[0]?.corpo === undefined;

process.stdout.write(JSON.stringify({ total: operacoes.length, falhas, ramos }));
