// Painel Open Notas BR — sem framework, sem dependência.
//
// Regras que este arquivo respeita e que o teste verifica:
// - a chave da API fica só em `sessionStorage` (some ao fechar a aba) e nunca vai para lugar nenhum
//   além do cabeçalho `X-API-Key` da própria API;
// - todo caminho chamado aqui é uma rota que existe no OpenAPI (`tests/test_painel_web.py` compara);
// - mensagem de erro mostra o `codigo` estável e a `proxima_acao` do catálogo — quem opera não deve
//   precisar abrir o código para saber o que fazer.

const CHAVE = "opennotas.api_key";
const ROTAS = {
  status: "/v1/nfe/status",
  emitir: "/v1/nfe/emitir",
  situacao: "/v1/nfe/{chave}/situacao",
  reconciliar: "/v1/nfe/{chave}/reconciliar",
  danfe: "/v1/nfe/{chave}/danfe",
  documentos: "/v1/nfe/documentos",
};

const $ = (seletor) => document.querySelector(seletor);

function chaveApi() {
  return sessionStorage.getItem(CHAVE) || "";
}

function anunciar(texto, erro = false) {
  const estado = $("#estado");
  estado.textContent = texto;
  estado.style.borderColor = erro ? "var(--alerta)" : "var(--linha)";
  estado.style.color = erro ? "var(--alerta)" : "var(--tinta)";
}

function mostrar(saida, dados) {
  saida.textContent = typeof dados === "string" ? dados : JSON.stringify(dados, null, 2);
}

function falha(saida, problema) {
  const partes = [];
  if (problema.codigo) partes.push(`código: ${problema.codigo}`);
  if (problema.detail) partes.push(problema.detail);
  if (problema.proxima_acao) partes.push(`o que fazer: ${problema.proxima_acao}`);
  mostrar(saida, partes.join("\n") || "falha sem detalhe");
}

async function chamar(metodo, caminho, { corpo, cabecalhos } = {}) {
  const resposta = await fetch(caminho, {
    method: metodo,
    headers: {
      "X-API-Key": chaveApi(),
      Accept: "application/json",
      ...(corpo ? { "Content-Type": "application/json" } : {}),
      ...(cabecalhos || {}),
    },
    body: corpo ? JSON.stringify(corpo) : undefined,
  });

  if (resposta.status === 401 || resposta.status === 403) {
    anunciar("Chave recusada ou sem o escopo necessário.", true);
  }
  if (!resposta.ok) {
    const problema = await resposta.json().catch(() => ({}));
    throw problema;
  }
  return resposta;
}

// --- credencial -------------------------------------------------------------------------------

$("#form-credencial").addEventListener("submit", (evento) => {
  evento.preventDefault();
  const valor = $("#api-key").value.trim();
  if (!valor) {
    anunciar("Informe a chave da API.", true);
    return;
  }
  sessionStorage.setItem(CHAVE, valor);
  $("#api-key").value = "";
  anunciar("Conectado. A chave fica apenas nesta aba.");
});

if (chaveApi()) {
  anunciar("Conectado. A chave fica apenas nesta aba.");
}

// --- status do serviço ------------------------------------------------------------------------

$("#form-status").addEventListener("submit", async (evento) => {
  evento.preventDefault();
  const saida = $("#saida-status");
  const uf = $("#uf-status").value.trim().toUpperCase();
  const ambiente = $("#ambiente-status").value;
  try {
    const resposta = await chamar("GET", `${ROTAS.status}?uf=${uf}&ambiente=${ambiente}`);
    const dados = await resposta.json();
    mostrar(saida, dados);
    anunciar(`Serviço consultado: cStat ${dados.cstat}.`);
  } catch (problema) {
    falha(saida, problema);
    anunciar("Falha ao consultar o status.", true);
  }
});

// --- emissão ----------------------------------------------------------------------------------

$("#form-emitir").addEventListener("submit", async (evento) => {
  evento.preventDefault();
  const saida = $("#saida-emitir");
  let pedido;
  try {
    pedido = JSON.parse($("#pedido").value);
  } catch {
    mostrar(saida, "O pedido precisa ser JSON válido.");
    anunciar("JSON inválido no pedido.", true);
    return;
  }

  // A chave é gerada uma vez por envio e fica no botão: repetir o clique reusa a mesma chave, então a API
  // devolve o MESMO documento em vez de emitir outro.
  const botao = evento.submitter;
  if (!botao.dataset.idempotencia) {
    botao.dataset.idempotencia = crypto.randomUUID();
  }

  try {
    const resposta = await chamar("POST", ROTAS.emitir, {
      corpo: pedido,
      cabecalhos: { "Idempotency-Key": botao.dataset.idempotencia },
    });
    const dados = await resposta.json();
    mostrar(saida, dados);
    if (dados.autorizada) {
      anunciar(`Autorizada: chave ${dados.chave}.`);
      prepararDanfe(dados.chave);
    } else if (dados.recibo) {
      anunciar(`Lote em processamento. Recibo ${dados.recibo} — consulte o recibo para o desfecho.`);
    } else {
      anunciar(`Não autorizada: cStat ${dados.cstat}.`);
    }
  } catch (problema) {
    falha(saida, problema);
    anunciar("Falha na transmissão.", true);
  }
});

// --- consulta, reconciliação e DANFE ----------------------------------------------------------

function chaveDoFormulario() {
  const chave = $("#chave").value.trim();
  const uf = $("#uf-consulta").value.trim().toUpperCase();
  if (chave.length !== 44 || !/^\d+$/.test(chave)) {
    throw new Error("A chave de acesso precisa ter 44 dígitos.");
  }
  if (uf.length !== 2) {
    throw new Error("Informe a UF com 2 letras.");
  }
  return { chave, uf };
}

function prepararDanfe(chave) {
  const link = $("#link-danfe");
  link.href = ROTAS.danfe.replace("{chave}", encodeURIComponent(chave));
  link.removeAttribute("aria-disabled");
}

$("#form-consulta").addEventListener("click", async (evento) => {
  const botao = evento.target.closest("[data-acao]");
  if (!botao) return;

  const saida = $("#saida-consulta");
  let alvo;
  try {
    alvo = chaveDoFormulario();
  } catch (erro) {
    mostrar(saida, erro.message);
    anunciar(erro.message, true);
    return;
  }

  const acao = botao.dataset.acao;
  const caminho =
    acao === "reconciliar"
      ? ROTAS.reconciliar.replace("{chave}", encodeURIComponent(alvo.chave))
      : ROTAS.situacao.replace("{chave}", encodeURIComponent(alvo.chave));

  try {
    const resposta = await chamar(acao === "reconciliar" ? "POST" : "GET", `${caminho}?uf=${alvo.uf}`);
    const dados = await resposta.json();
    mostrar(saida, dados);
    if (dados.autorizada) {
      prepararDanfe(alvo.chave);
      anunciar(`Documento autorizado (cStat ${dados.cstat}).`);
    } else {
      anunciar(`Sem autorização: cStat ${dados.cstat}.`);
    }
  } catch (problema) {
    falha(saida, problema);
    anunciar("Falha na consulta.", true);
  }
});

// --- notas emitidas ---------------------------------------------------------------------------

function celula(rotulo, texto, classe) {
  const td = document.createElement("td");
  td.dataset.rotulo = rotulo;
  if (classe) td.className = classe;
  td.textContent = texto;
  return td;
}

function linhaNota(nota) {
  const linha = document.createElement("tr");

  linha.append(celula("Chave", nota.chave || "—", "chave"));
  linha.append(celula("Número/série", `${nota.numero || "—"}/${nota.serie || "—"}`));

  const situacao = document.createElement("td");
  situacao.dataset.rotulo = "Situação";
  const selo = document.createElement("span");
  selo.className = `selo ${nota.autorizado ? "ok" : "pendente"}`;
  selo.textContent = nota.autorizado ? "Autorizada" : nota.cstat || "Sem confirmação";
  situacao.append(selo);
  linha.append(situacao);

  linha.append(celula("Protocolo", nota.protocolo || "—"));

  const danfe = document.createElement("td");
  danfe.dataset.rotulo = "DANFE";
  if (nota.autorizado && nota.chave) {
    const link = document.createElement("a");
    link.href = ROTAS.danfe.replace("{chave}", encodeURIComponent(nota.chave));
    link.textContent = "PDF";
    danfe.append(link);
  } else {
    danfe.textContent = "—";
  }
  linha.append(danfe);

  return linha;
}

async function carregarNotas() {
  const corpo = $("#corpo-notas");
  if (!chaveApi()) {
    corpo.replaceChildren();
    const aviso = document.createElement("tr");
    aviso.append(celula("Aviso", "Conecte com a chave da API para ver as notas."));
    corpo.append(aviso);
    return;
  }

  try {
    const resposta = await chamar("GET", `${ROTAS.documentos}?limite=20`);
    const dados = await resposta.json();
    corpo.replaceChildren();
    if (!dados.itens.length) {
      const vazio = document.createElement("tr");
      vazio.append(celula("Aviso", "Nenhuma nota emitida ainda."));
      corpo.append(vazio);
      return;
    }
    corpo.append(...dados.itens.map(linhaNota));
    anunciar(`${dados.itens.length} nota(s) na lista.`);
  } catch (problema) {
    corpo.replaceChildren();
    const erro = document.createElement("tr");
    erro.append(celula("Erro", problema.detail || "falha ao listar", "vazio"));
    corpo.append(erro);
    anunciar("Falha ao carregar a lista.", true);
  }
}

$("#atualizar-notas").addEventListener("click", carregarNotas);

// Depois de conectar, a lista é a primeira coisa útil a mostrar.
$("#form-credencial").addEventListener("submit", () => carregarNotas());

document.addEventListener("DOMContentLoaded", carregarNotas);
