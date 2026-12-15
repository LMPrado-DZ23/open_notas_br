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
  cancelar: "/v1/nfe/{chave}/cancelar",
  cartaCorrecao: "/v1/nfe/{chave}/carta-correcao",
  inutilizar: "/v1/nfe/inutilizacao",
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
  selo.textContent = nota.autorizado ? "Autorizada" : nota.protocolo ? "Cancelada" : nota.cstat || "Sem confirmação";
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

// --- cancelamento e carta de correção ---------------------------------------------------------

const ROTULOS_EVENTO = {
  cancelar: { rotulo: "Justificativa do cancelamento", minimo: 15, maximo: 255 },
  corrigir: { rotulo: "Correção a considerar", minimo: 15, maximo: 1000 },
};

function prepararCampoEvento(acao) {
  const config = ROTULOS_EVENTO[acao];
  $("#rotulo-texto-evento").textContent = config.rotulo;
  const campo = $("#texto-evento");
  campo.minLength = config.minimo;
  campo.maxLength = config.maximo;
  campo.value = "";
}

function textoDoEvento(acao) {
  const config = ROTULOS_EVENTO[acao];
  const texto = $("#texto-evento").value.trim();
  if (texto.length < config.minimo || texto.length > config.maximo) {
    throw new Error(
      `O texto precisa ter de ${config.minimo} a ${config.maximo} caracteres (tem ${texto.length}).`,
    );
  }
  return texto;
}

function chaveDoEvento() {
  const chave = $("#chave-evento").value.trim();
  if (chave.length !== 44 || !/^\d+$/.test(chave)) {
    throw new Error("A chave de acesso precisa ter 44 dígitos.");
  }
  return chave;
}

async function enviarEvento(acao) {
  const saida = $("#saida-evento");
  let chave;
  let texto;
  try {
    chave = chaveDoEvento();
    texto = textoDoEvento(acao);
  } catch (erro) {
    mostrar(saida, erro.message);
    anunciar(erro.message, true);
    return;
  }

  // Ação irreversível pede confirmação explícita: o painel não pode ser o único passo.
  const pergunta =
    acao === "cancelar"
      ? "Cancelar esta NF-e? A operação vai à SEFAZ e não pode ser desfeita aqui."
      : "Registrar esta carta de correção na SEFAZ?";
  if (!window.confirm(pergunta)) {
    return;
  }

  const caminho =
    acao === "cancelar" ? ROTAS.cancelar : ROTAS.cartaCorrecao;
  const corpo = acao === "cancelar" ? { justificativa: texto } : { correcao: texto };

  try {
    const resposta = await chamar("POST", caminho.replace("{chave}", encodeURIComponent(chave)), {
      corpo,
    });
    const dados = await resposta.json();
    mostrar(saida, dados);
    if (dados.ja_estava_registrado) {
      anunciar("A SEFAZ confirmou que o evento já estava registrado.");
    } else if (dados.registrado) {
      anunciar(`Evento registrado (cStat ${dados.cstat}, protocolo ${dados.protocolo}).`);
    } else {
      anunciar(`Evento não registrado (cStat ${dados.cstat}).`, true);
    }
    carregarNotas();
  } catch (problema) {
    falha(saida, problema);
    anunciar("Falha ao registrar o evento.", true);
  }
}

$("#form-evento").addEventListener("click", (evento) => {
  const botao = evento.target.closest("[data-acao]");
  if (!botao) return;
  evento.preventDefault();
  prepararCampoEvento(botao.dataset.acao);
  enviarEvento(botao.dataset.acao);
});

$("#form-evento").addEventListener("submit", (evento) => {
  evento.preventDefault();
});

// --- inutilização de numeração ----------------------------------------------------------------

$("#form-inutilizar").addEventListener("submit", async (evento) => {
  evento.preventDefault();
  const saida = $("#saida-inutilizar");
  const pedido = {
    uf: $("#uf-inut").value.trim().toUpperCase(),
    ano: $("#ano-inut").value.trim(),
    serie: Number($("#serie-inut").value),
    numero_inicial: Number($("#inicial-inut").value),
    numero_final: Number($("#final-inut").value),
    justificativa: $("#justificativa-inut").value.trim(),
    ambiente: $("#ambiente-inut").value,
  };

  if (pedido.numero_inicial > pedido.numero_final) {
    mostrar(saida, "O número inicial não pode ser maior que o final.");
    anunciar("Faixa invertida.", true);
    return;
  }
  if (pedido.justificativa.length < 15 || pedido.justificativa.length > 255) {
    mostrar(saida, "A justificativa precisa ter de 15 a 255 caracteres.");
    anunciar("Justificativa fora do tamanho.", true);
    return;
  }

  if (
    !window.confirm(
      `Inutilizar a faixa ${pedido.serie}/${pedido.numero_inicial}-${pedido.numero_final} em ${pedido.uf}? A faixa vai à SEFAZ e não pode ser reaproveitada.`,
    )
  ) {
    return;
  }

  try {
    const resposta = await chamar("POST", ROTAS.inutilizar, { corpo: pedido });
    const dados = await resposta.json();
    mostrar(saida, dados);
    if (dados.homologada) {
      anunciar(`Inutilização homologada (protocolo ${dados.protocolo}).`);
    } else {
      anunciar(`Sem homologação nova: cStat ${dados.cstat}.`, true);
    }
  } catch (problema) {
    falha(saida, problema);
    anunciar("Falha na inutilização.", true);
  }
});
