/**
 * Pede todas as cidades pelo método gerado e escreve no stdout o caminho pedido.
 * Chamado por `tests/test_sdk_typescript_execucao.py`, que decide se passou.
 */
import { ClienteNotas } from "../../clients/typescript/src/index.ts";

const pedidos: string[] = [];
const cliente = new ClienteNotas({
  baseUrl: "https://api.exemplo.com",
  apiKey: "chave",
  fetch: (async (url: string | URL | Request) => {
    pedidos.push(String(url).replace("https://api.exemplo.com", ""));
    return new Response("{}", { headers: { "content-type": "application/json" } });
  }) as typeof fetch,
});

await cliente.rotas.getV1Municipios({ consulta: { abrangencia: "todas", uf: "GO" } });

process.stdout.write(JSON.stringify({ pedidos }));
