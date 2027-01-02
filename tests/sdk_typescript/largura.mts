/**
 * Executa os métodos escritos à mão que devolvem o cupom da NFC-e (e a prévia) e escreve no stdout o caminho que cada um pediu.
 * Chamado por `tests/test_sdk_typescript_execucao.py`, que decide se passou.
 */
import { ClienteNotas } from "../../clients/typescript/src/index.ts";

const pedidos: string[] = [];
const cliente = new ClienteNotas({
  baseUrl: "https://api.exemplo.com",
  apiKey: "chave",
  fetch: (async (url: string | URL | Request) => {
    pedidos.push(String(url).replace("https://api.exemplo.com", ""));
    return new Response("%PDF-1.7");
  }) as typeof fetch,
});

await cliente.pdfV2("nfce", "pedido-1");
await cliente.pdfV2("nfce", "pedido-1", "58");
await cliente.previaV2("nfce", { referencia: "pedido-1" }, { largura: "58" });
await cliente.previaV2("cte", { referencia: "pedido-1" });
await cliente.representacaoContingencia("CHAVE");
await cliente.representacaoContingencia("CHAVE", "estabelecimento", "58");

process.stdout.write(JSON.stringify({ pedidos }));
