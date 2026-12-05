/**
 * Cliente TypeScript do open_notas_br — **somente rotas que existem**.
 *
 * Regra de honestidade: se a rota não existe na API, este arquivo não tem o método. Não há
 * `emitirNfce`, `cartaCorrecao`, `inutilizar` nem `manifestar` porque não há endpoint para eles; um método
 * que sempre lança erro só transfere a mentira para o autocomplete do ERP.
 *
 * O que este cliente cobre hoje:
 * - tenant, configuração fiscal e certificado A1;
 * - venda paga → NFS-e pelo conector DZ23 (idempotente por `evento_id`);
 * - emissão direta de NFS-e, consulta, cancelamento, representação (PDF) e DANFSe;
 * - NF-e modelo 55: gerar, **emitir**, status do serviço, situação por chave, reconciliação, recibo e DANFE;
 * - erro tipado com `codigo` estável (o ERP compara código, nunca mensagem).
 *
 * O contrato completo está em `docs/integrations/dz23.md`.
 */

/** Resultado de `POST /v1/nfe/emitir`. `autorizada` só é `true` com protocolo do autorizador. */
export interface NfeEmitida {
  chave: string;
  numero: number;
  serie: number;
  cstat: string;
  autorizada: boolean;
  protocolo: string | null;
  recibo: string | null;
  motivo: string | null;
  xml_autorizado: string | null;
  ja_existia: boolean;
}

/** `GET /v1/nfe/status`. */
export interface NfeStatus {
  uf: string;
  ambiente: string;
  cstat: string;
  motivo: string | null;
  circuito: string;
  observacao: string;
}

/** `GET /v1/nfe/{chave}/situacao`. */
export interface NfeSituacao {
  chave: string;
  cstat: string;
  motivo: string | null;
  autorizada: boolean;
  protocolo: string | null;
}

/** `POST /v1/nfe/{chave}/reconciliar`. */
export interface NfeReconciliacao extends NfeSituacao {
  xml_autorizado: string | null;
  documento_autorizado: boolean;
}

/** `POST /v1/nfe/recibos/{recibo}`. */
export interface NfeRecibo {
  recibo: string;
  cstat: string;
  motivo: string | null;
  processado: boolean;
  em_processamento: boolean;
  autorizadas: number;
  documentos_atualizados: number;
  chaves: string[];
}

/** Código do catálogo de erros: causa (`mensagem`), ação (`proxima_acao`) e se adianta repetir. */
export interface ErroCatalogo {
  codigo: string;
  status: number;
  titulo: string;
  mensagem: string;
  proxima_acao: string;
  retryable: boolean;
  origem: string;
}

/** Roteiro de credenciamento de uma UF para um documento. `conferido: false` = roteiro genérico. */
export interface RoteiroCredenciamento {
  uf: string;
  documento: string;
  status: string;
  conferido: boolean;
  exige_acao_da_software_house: boolean;
  credenciamento: string | null;
  homologacao_separada: boolean | null;
  onde_gerar_csc: string | null;
  passos: Array<{ titulo: string; detalhe: string | null }>;
  observacoes: string[];
}

/** Município do padrão nacional da NFS-e, com adesão e população. */
export interface MunicipioNfse {
  uf: string;
  municipio: string;
  cnpj: string;
  status_convenio: string;
  atende_padrao_nacional: boolean;
  populacao: number | null;
  inicio_vigencia: string;
}

/** Resultado de uma manifestação registrada. */
/** Evento da reforma (IBS/CBS) registrado no autorizador. */
export interface EventoRtcRegistrado {
  chave: string;
  tipo_evento: string;
  descricao: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  ja_estava_registrado: boolean;
}

export interface ManifestacaoRegistrada {
  chave: string;
  tipo_evento: string;
  descricao: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  ja_estava_registrada: boolean;
}

/** Documento recebido por distribuição DF-e. */
export interface DocumentoRecebido {
  nsu: string;
  schema: string;
  chave: string | null;
  recebido_em: string;
  xml: string;
}

/** Resultado da simulação: valores por item, totais e o critério de arredondamento. */
export interface SimulacaoDocumento {
  itens: Array<{
    descricao: string | null;
    quantidade: string;
    valor_unitario: string;
    valor_total: string;
    base: string;
    tributos: Array<{ tributo: string; base: string; aliquota: string; valor: string; modo: string }>;
    total_tributos: string;
  }>;
  valor_produtos: string;
  total_tributos: string;
  total_documento: string;
  memoria: Record<string, string>;
}

/** Memória de cálculo devolvida pela API: valor, casas e o critério de arredondamento. */
export interface CalculoTributo {
  tributo: string;
  base: string;
  aliquota: string;
  valor: string;
  casas: number;
  modo: string;
  fonte_casas: string;
  fonte_modo: string;
}

/** Desfecho de uma inutilização de numeração. `homologada` só é `true` com cStat 102. */
export interface NfeInutilizacao {
  cuf: string;
  ano: string;
  serie: string;
  numero_inicial: string;
  numero_final: string;
  cstat: string | null;
  motivo: string | null;
  protocolo: string | null;
  homologada: boolean;
}

/** Desfecho de um evento de NF-e (cancelamento ou carta de correção). */
export interface NfeEvento {
  chave: string;
  tipo_evento: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  /** `true` quando o evento está registrado — inclusive no caso de duplicidade (cStat 573). */
  registrado: boolean;
  ja_estava_registrado: boolean;
}

/** Página da lista de notas emitidas. `proxima_pagina` é cursor opaco. */
export interface ListaDocumentos {
  itens: Array<{
    chave: string | null;
    numero: string | null;
    serie: string | null;
    cstat: string | null;
    motivo: string | null;
    protocolo: string | null;
    autorizado: boolean;
    criado_em: string;
  }>;
  proxima_pagina: string | null;
}

/** Códigos estáveis do catálogo de erros. Comparar `codigo`, nunca `message`. */
export type CodigoErro =
  | "AUTORIZADOR_INACESSIVEL"
  | "CANCELAMENTO_NFCE_CONFLITO"
  | "CERTIFICADO_AUSENTE"
  | "CERTIFICADO_VENCIDO"
  | "CONTINGENCIA_NAO_SUPORTADA"
  | "COTA_EXCEDIDA"
  | "DOCUMENTO_NAO_ENCONTRADO"
  | "ESCOPO_INSUFICIENTE"
  | "IDEMPOTENCIA_EM_ANDAMENTO"
  | "LIMITADOR_INDISPONIVEL"
  | "MUNICIPIO_NAO_ADERENTE"
  | "NFCE_NAO_SUPORTADA"
  | "NFE_REFORMA_SEM_FONTE"
  | "PEDIDO_INVALIDO"
  | "REPRESENTACAO_BLOQUEADA"
  | "SIMULACAO_FISCAL_DESABILITADA"
  | "TRANSMISSAO_NAO_DISPONIVEL";

/** Corpo `application/problem+json` devolvido pela API. */
export interface Problema {
  type: string;
  title: string;
  status: number;
  detail: string;
  origem?: string;
  retryable?: boolean;
  /** Presente nos erros do catálogo. */
  codigo?: CodigoErro;
  /** O que fazer sem abrir o código. */
  proxima_acao?: string;
  [extra: string]: unknown;
}

/** Erro de cliente com status e código preservados. `retryable=false` significa: não insista. */
export class ErroApi extends Error {
  readonly status: number;
  readonly codigo: CodigoErro | undefined;
  readonly proximaAcao: string | undefined;
  readonly retryable: boolean;
  readonly problema: Problema;

  constructor(problema: Problema) {
    super(problema.detail ?? problema.title ?? `HTTP ${problema.status}`);
    this.name = "ErroApi";
    this.status = problema.status;
    this.codigo = problema.codigo;
    this.proximaAcao = problema.proxima_acao;
    this.retryable = problema.retryable ?? problema.status >= 500;
    this.problema = problema;
  }
}

export interface TenantCriado {
  id: string;
  slug: string;
  nome: string;
  status: string;
  email_contato?: string | null;
  api_key_prefix: string;
  webhook_url?: string | null;
  created_at: string;
  /** Aparece **uma vez**, na criação. */
  api_key: string;
  /** Segredo do HMAC do webhook. */
  webhook_secret?: string | null;
}

export interface ConfigFiscal {
  municipio_ibge: string;
  uf: string;
  ambiente: "homologacao" | "producao";
  codigo_tributacao_nacional: string;
  serie_dps: string;
  aliquota_iss: number;
  simples_nacional?: boolean;
}

export interface Certificado {
  id: string;
  apelido?: string | null;
  valido_de?: string | null;
  valido_ate?: string | null;
  ativo?: boolean;
}

export interface VendaDz23 {
  evento_id: string;
  valor: number;
  descricao: string;
  competencia?: string;
  cliente?: { nome?: string; documento?: string; email?: string };
  pedido_id?: string;
}

export interface Emissao {
  valor: number;
  descricao: string;
  competencia?: string;
  tomador_documento?: string;
  tomador_nome?: string;
  tomador_email?: string;
  referencia_externa?: string;
  ambiente?: "homologacao" | "producao";
  municipio_ibge?: string;
  idempotency_key?: string;
}

export interface Cancelamento {
  c_motivo: string;
  x_motivo: string;
}

export interface Procedencia {
  fonte: string;
  sha256_origem: string;
  extraido_em: string;
  aviso?: string | null;
}

export interface ItemNcm {
  codigo: string;
  descricao: string;
  inicio: string;
  fim: string;
  vigente: boolean;
}

export interface ListaNcm {
  total: number;
  tamanho_tabela: number;
  itens: ItemNcm[];
  procedencia: Procedencia;
}

export interface ItemNbs {
  codigo: string;
  descricao: string;
  formato_origem: string;
  nivel: number;
}

export interface ListaNbs {
  total: number;
  tamanho_tabela: number;
  itens: ItemNbs[];
  procedencia: Procedencia;
}

export interface ItemCest {
  cest: string;
  item: string;
  descricao: string;
  ncms: string[];
  ncm_texto: string;
  ncm_parcial: boolean;
  revogado: boolean;
  contexto: string;
}

export interface ListaCest {
  total: number;
  tamanho_tabela: number;
  itens: ItemCest[];
  procedencia: Procedencia;
}

export interface ItemPedidoNfe {
  codigo?: string;
  descricao: string;
  ncm: string;
  cfop: string;
  unidade: string;
  quantidade: number | string;
  valor_unitario: number | string;
  desconto?: number | string;
  cst?: string;
  aliquota_icms?: number | string;
  valor_icms?: number | string;
}

export interface Endereco {
  logradouro: string;
  numero: string;
  bairro: string;
  municipio: string;
  codigo_municipio: string;
  uf: string;
  cep: string;
}

export interface PedidoNfe {
  emitente: Endereco & { cnpj: string; nome: string; ie: string; crt: string; telefone?: string };
  destinatario: Endereco & { documento: string; nome: string };
  itens: ItemPedidoNfe[];
  natureza_operacao?: string;
  modelo?: "55";
  ambiente?: "1" | "2";
  modalidade_frete?: string;
  informacoes_adicionais?: string;
  incluir_ibscbs?: boolean;
  validar_ncm?: boolean;
}

export interface NfeGerada {
  chave: string;
  xml: string;
  assinado: boolean;
  transmitido: false;
}

export interface Opcoes {
  baseUrl?: string;
  apiKey?: string;
  /** Injetável para teste; padrão `globalThis.fetch`. */
  fetch?: typeof fetch;
}

export class ClienteNotas {
  private readonly baseUrl: string;
  private readonly apiKey: string;
  private readonly http: typeof fetch;

  constructor(opcoes: Opcoes) {
    this.baseUrl = (opcoes.baseUrl ?? "http://localhost:8081").replace(/\/+$/, "");
    this.apiKey = opcoes.apiKey ?? "";
    this.http = opcoes.fetch ?? globalThis.fetch;
  }

  private cabecalhos(): Record<string, string> {
    return this.apiKey ? { "X-API-Key": this.apiKey } : {};
  }

  private async pedir<T>(caminho: string, init: RequestInit = {}): Promise<T> {
    const resposta = await this.http(`${this.baseUrl}${caminho}`, {
      ...init,
      headers: { ...this.cabecalhos(), ...(init.headers as Record<string, string> | undefined) },
    });

    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    if (resposta.status === 204) {
      return undefined as T;
    }
    return (await resposta.json()) as T;
  }

  /** `POST /v1/tenants` */
  criarTenant(dados: {
    slug: string;
    nome: string;
    email_contato?: string;
    webhook_url?: string;
  }): Promise<TenantCriado> {
    return this.pedir<TenantCriado>("/v1/tenants", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(dados),
    });
  }

  /** `GET /v1/me/config-fiscal` */
  obterConfigFiscal(): Promise<ConfigFiscal> {
    return this.pedir<ConfigFiscal>("/v1/me/config-fiscal");
  }

  /** `PUT /v1/me/config-fiscal` */
  salvarConfigFiscal(config: ConfigFiscal): Promise<ConfigFiscal> {
    return this.pedir<ConfigFiscal>("/v1/me/config-fiscal", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(config),
    });
  }

  /** `GET /v1/me/certificados` */
  listarCertificados(): Promise<Certificado[]> {
    return this.pedir<Certificado[]>("/v1/me/certificados");
  }

  /** `POST /v1/me/certificados` (multipart) */
  enviarCertificado(arquivo: Blob, senha: string, apelido?: string): Promise<Certificado> {
    const corpo = new FormData();
    corpo.append("arquivo", arquivo);
    corpo.append("senha", senha);
    if (apelido) {
      corpo.append("apelido", apelido);
    }
    return this.pedir<Certificado>("/v1/me/certificados", { method: "POST", body: corpo });
  }

  /** `POST /v1/integracoes/dz23/vendas` — venda paga vira **NFS-e** (não NF-e). */
  registrarVendaPaga(venda: VendaDz23): Promise<unknown> {
    return this.pedir("/v1/integracoes/dz23/vendas", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(venda),
    });
  }

  /** `POST /v1/emissoes` */
  emitirNfse(emissao: Emissao): Promise<unknown> {
    return this.pedir("/v1/emissoes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(emissao),
    });
  }

  /** `GET /v1/emissoes` */
  listarEmissoes(): Promise<unknown[]> {
    return this.pedir<unknown[]>("/v1/emissoes");
  }

  /** `GET /v1/emissoes/{invoice_id}` */
  obterEmissao(invoiceId: string): Promise<unknown> {
    return this.pedir(`/v1/emissoes/${encodeURIComponent(invoiceId)}`);
  }

  /** `POST /v1/emissoes/{invoice_id}/cancelamento` (NFS-e nacional) */
  cancelarEmissao(invoiceId: string, cancelamento: Cancelamento): Promise<unknown> {
    return this.pedir(`/v1/emissoes/${encodeURIComponent(invoiceId)}/cancelamento`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(cancelamento),
    });
  }

  /** `GET /v1/emissoes/{invoice_id}/representacao` — PDF (DANFSe). */
  async representacaoPdf(invoiceId: string): Promise<ArrayBuffer> {
    const resposta = await this.http(
      `${this.baseUrl}/v1/emissoes/${encodeURIComponent(invoiceId)}/representacao`,
      { headers: this.cabecalhos() },
    );
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.arrayBuffer();
  }

  /** `GET /v1/tabelas/ncm?q=` — busca por código ou descrição (sem acento). */
  buscarNcm(termo: string, limite = 20): Promise<ListaNcm> {
    const consulta = new URLSearchParams({ q: termo, limite: String(limite) });
    return this.pedir<ListaNcm>(`/v1/tabelas/ncm?${consulta.toString()}`);
  }

  /** `GET /v1/tabelas/ncm/{codigo}` — consulta com vigência opcional. */
  consultarNcm(codigo: string, quando?: string): Promise<ItemNcm> {
    const consulta = quando ? `?quando=${encodeURIComponent(quando)}` : "";
    return this.pedir<ItemNcm>(`/v1/tabelas/ncm/${encodeURIComponent(codigo)}${consulta}`);
  }

  /** `GET /v1/tabelas/nbs?q=` */
  buscarNbs(termo: string, limite = 20): Promise<ListaNbs> {
    const consulta = new URLSearchParams({ q: termo, limite: String(limite) });
    return this.pedir<ListaNbs>(`/v1/tabelas/nbs?${consulta.toString()}`);
  }

  /** `GET /v1/tabelas/nbs/{codigo}` */
  consultarNbs(codigo: string): Promise<ItemNbs> {
    return this.pedir<ItemNbs>(`/v1/tabelas/nbs/${encodeURIComponent(codigo)}`);
  }

  /** `GET /v1/tabelas/cest?q=` — só CEST vigente. */
  buscarCest(termo: string, limite = 20): Promise<ListaCest> {
    const consulta = new URLSearchParams({ q: termo, limite: String(limite) });
    return this.pedir<ListaCest>(`/v1/tabelas/cest?${consulta.toString()}`);
  }

  /** `GET /v1/tabelas/cest/{codigo}` — inclui revogado, com a flag. */
  consultarCest(codigo: string): Promise<ItemCest[]> {
    return this.pedir<ItemCest[]>(`/v1/tabelas/cest/${encodeURIComponent(codigo)}`);
  }

  /**
   * `POST /v1/nfe/gerar` — monta e assina a NF-e e devolve o XML, **sem transmitir** (`transmitido: false`).
   *
   * Para transmitir use `emitirNfe`. Esta rota existe para quem quer o XML na mão (conferência, arquivo).
   */
  gerarNfe(pedido: PedidoNfe): Promise<NfeGerada> {
    return this.pedir<NfeGerada>("/v1/nfe/gerar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }
  /** `GET /v1/nfe/documentos` — notas do tenant, mais recentes primeiro (cursor, não offset). */
  listarDocumentos(opcoes: {
    limite?: number;
    cursor?: string;
    apenasAutorizados?: boolean;
  } = {}): Promise<ListaDocumentos> {
    const parametros = new URLSearchParams({ limite: String(opcoes.limite ?? 20) });
    if (opcoes.cursor) parametros.set("cursor", opcoes.cursor);
    if (opcoes.apenasAutorizados) parametros.set("apenas_autorizados", "true");
    return this.pedir<ListaDocumentos>(`/v1/nfe/documentos?${parametros.toString()}`);
  }

  /**
   * `POST /v1/nfe/emitir` — transmite de verdade.
   *
   * Exige chave com escopo explícito e `Idempotency-Key`. Repetir a **mesma** chave devolve o mesmo
   * documento (`ja_existia: true`), então o retry do lado do cliente é seguro apenas com a chave repetida.
   */
  emitirNfe(pedido: PedidoNfe, idempotencyKey: string): Promise<NfeEmitida> {
    return this.pedir<NfeEmitida>("/v1/nfe/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/nfe/status` — situação do serviço de autorização. `cStat 107` **não** é autorização. */
  statusNfe(uf: string, ambiente: "1" | "2" = "2"): Promise<NfeStatus> {
    return this.pedir<NfeStatus>(`/v1/nfe/status?uf=${encodeURIComponent(uf)}&ambiente=${ambiente}`);
  }

  /** `GET /v1/nfe/{chave}/situacao` — o que a SEFAZ responde sobre a chave (não altera nada). */
  consultarSituacaoNfe(chave: string, uf: string): Promise<NfeSituacao> {
    return this.pedir<NfeSituacao>(
      `/v1/nfe/${encodeURIComponent(chave)}/situacao?uf=${encodeURIComponent(uf)}`,
    );
  }

  /**
   * `POST /v1/nfe/{chave}/reconciliar` — resolve documento em `SEM_CONF`.
   *
   * Use **depois** de um `AUTORIZADOR_INACESSIVEL`: consulta a chave e aplica o veredito, evitando
   * reenvio às cegas (que duplicaria).
   */
  reconciliarNfe(chave: string, uf: string): Promise<NfeReconciliacao> {
    return this.pedir<NfeReconciliacao>(
      `/v1/nfe/${encodeURIComponent(chave)}/reconciliar?uf=${encodeURIComponent(uf)}`,
      { method: "POST" },
    );
  }

  /** `POST /v1/nfe/recibos/{recibo}` — desfecho do lote assíncrono (`105`). */
  consultarReciboNfe(recibo: string, uf: string): Promise<NfeRecibo> {
    return this.pedir<NfeRecibo>(
      `/v1/nfe/recibos/${encodeURIComponent(recibo)}?uf=${encodeURIComponent(uf)}`,
      { method: "POST" },
    );
  }

  /** `POST /v1/nfe/{chave}/cancelar` — evento 110111. `cStat 573` volta como `ja_estava_registrado`. */
  cancelarNfe(chave: string, justificativa: string): Promise<NfeEvento> {
    return this.pedir<NfeEvento>(`/v1/nfe/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
  }

  /** `POST /v1/nfe/{chave}/carta-correcao` — evento 110110. */
  cartaCorrecaoNfe(chave: string, correcao: string): Promise<NfeEvento> {
    return this.pedir<NfeEvento>(`/v1/nfe/${encodeURIComponent(chave)}/carta-correcao`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ correcao }),
    });
  }

  /** `GET /v1/erros` — catálogo com causa e ação, opcionalmente filtrado por origem. */
  catalogoErros(origem?: string): Promise<ErroCatalogo[]> {
    const sufixo = origem ? `?origem=${encodeURIComponent(origem)}` : "";
    return this.pedir<ErroCatalogo[]>(`/v1/erros${sufixo}`);
  }

  /** `GET /v1/erros/{codigo}` — detalhe de um código do catálogo. */
  erro(codigo: string): Promise<ErroCatalogo> {
    return this.pedir<ErroCatalogo>(`/v1/erros/${encodeURIComponent(codigo)}`);
  }

  /**
   * `GET /v1/cadastro/credenciamento/{uf}` — passo a passo da UF para um documento.
   *
   * `conferido: false` significa roteiro **genérico**: a tela deve avisar. `exige_acao_da_software_house`
   * (PR, SC e PA) significa que a ação é da software house, não do cliente.
   */
  roteiroCredenciamento(uf: string, documento = "55"): Promise<RoteiroCredenciamento> {
    return this.pedir<RoteiroCredenciamento>(
      `/v1/cadastro/credenciamento/${encodeURIComponent(uf)}?documento=${documento}`,
    );
  }

  /** `GET /v1/cadastro/credenciamento` — UFs com roteiro próprio e estado de cada uma. */
  async ufsCredenciamento(): Promise<Array<{ uf: string; status: string; exige_acao_da_software_house: boolean; documentos: string[] }>> {
    return this.pedir(`/v1/cadastro/credenciamento`);
  }

  /** `GET /v1/cadastro/nfse/cobertura` — quantos municípios o padrão nacional atende. */
  coberturaNfse(): Promise<{ total: number; atendidos_padrao_nacional: number; dependem_de_driver_municipal: number }> {
    return this.pedir("/v1/cadastro/nfse/cobertura");
  }

  /** `GET /v1/cadastro/nfse/municipios` — municípios da UF, priorizados por adesão e população. */
  municipiosNfse(uf: string, limite = 50): Promise<MunicipioNfse[]> {
    return this.pedir<MunicipioNfse[]>(
      `/v1/cadastro/nfse/municipios?uf=${encodeURIComponent(uf)}&limite=${limite}`,
    );
  }

  /**
   * `POST /v1/nfe/dfe/consultar` — consulta o Ambiente Nacional e grava o que voltou.
   *
   * Informe **um** modo: `ult_nsu`, `nsu` ou `chave`. `consumo_indevido` verdadeiro significa **não repetir
   * agora**.
   */
  consultarDfe(pedido: {
    ult_nsu?: string;
    nsu?: string;
    chave?: string;
    ambiente?: "1" | "2";
  }): Promise<{
    cstat: string;
    motivo: string | null;
    ultimo_nsu: string;
    max_nsu: string;
    documentos_gravados: number;
    documentos_repetidos: number;
    lacunas: string[];
    consumo_indevido: boolean;
    deve_continuar: boolean;
  }> {
    return this.pedir("/v1/nfe/dfe/consultar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/nfe/{chave}/manifestar` — manifestação do destinatário.
   *
   * `210200` confirmação, `210210` **ciência**, `210220` desconhecimento, `210240` não realizada. `justificativa`
   * é obrigatória só nos dois últimos.
   */
  manifestar(
    chave: string,
    pedido: { tipo: "210200" | "210210" | "210220" | "210240"; justificativa?: string; ambiente?: "1" | "2" },
  ): Promise<ManifestacaoRegistrada> {
    return this.pedir<ManifestacaoRegistrada>(`/v1/nfe/${chave}/manifestar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/nfe/{chave}/eventos-rtc` — evento da reforma (IBS/CBS) na nota já emitida.
   *
   * `112110` efetivo pagamento, `112120` importação ALC/ZFM, `112130` perecimento no transporte,
   * `112140` fornecimento não realizado, `112150` nova previsão de entrega.
   */
  eventoRtc(
    chave: string,
    pedido: {
      tipo: "112110" | "112120" | "112130" | "112140" | "112150";
      numero_item?: string;
      quantidade?: string;
      unidade?: string;
      valor_ibs?: string;
      valor_cbs?: string;
      valor_ibs_estorno?: string;
      valor_cbs_estorno?: string;
      ind_quitacao?: string;
      data_previsao_entrega?: string;
      ambiente?: "1" | "2";
    },
  ): Promise<EventoRtcRegistrado> {
    return this.pedir<EventoRtcRegistrado>(
      `/v1/nfe/${encodeURIComponent(chave)}/eventos-rtc`,
      {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/nfe/{chave}/eventos-rtc` — histórico dos eventos da reforma registrados. */
  eventosRtc(chave: string): Promise<{
    chave: string;
    eventos: Array<{
      chave: string;
      tipo_evento: string;
      sequencia: number;
      cstat: string;
      motivo: string | null;
      protocolo: string | null;
      registrado_em: string;
    }>;
  }> {
    return this.pedir(`/v1/nfe/${encodeURIComponent(chave)}/eventos-rtc`);
  }

  /** `GET /v1/nfe/{chave}/manifestacoes` — histórico do que já foi registrado. */
  manifestacoes(chave: string): Promise<{
    chave: string;
    manifestacoes: Array<{
      chave: string;
      tipo_evento: string;
      sequencia: number;
      cstat: string;
      motivo: string | null;
      protocolo: string | null;
      registrada_em: string;
    }>;
  }> {
    return this.pedir(`/v1/nfe/${chave}/manifestacoes`);
  }

  /**
   * `GET /v1/nfe/dfe/recebidos` — documentos recebidos por distribuição DF-e.
   *
   * O `xml` volta **descomprimido**; `schema` diz se é resumo, nota inteira ou evento.
   */
  recebidosDfe(limite = 20): Promise<{ total: number; documentos: DocumentoRecebido[] }> {
    return this.pedir(`/v1/nfe/dfe/recebidos?limite=${limite}`);
  }

  /**
   * `GET /v1/nfe/dfe/controle` — último NSU e **lacunas** a fechar antes de confiar na lista.
   */
  controleDfe(): Promise<{ ultimo_nsu: string; max_nsu: string; lacunas: string[] }> {
    return this.pedir("/v1/nfe/dfe/controle");
  }

  /**
   * `POST /v1/tributario/simular` — prévia item a item com memória, antes de emitir.
   *
   * As alíquotas são **informadas por você**: o motor não define alíquota.
   */
  simularDocumento(pedido: {
    itens: Array<{
      descricao?: string;
      quantidade: string | number;
      valor_unitario: string | number;
      base?: string | number;
    }>;
    tributos: Array<{ tributo: string; aliquota: string | number }>;
  }): Promise<SimulacaoDocumento> {
    return this.pedir<SimulacaoDocumento>("/v1/tributario/simular", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/tributario/calcular` — aritmética com memória de cálculo.
   *
   * `aliquota` é **percentual**: `18` = 18%. A resposta traz `modo` e `fonte_*`.
   */
  calcularTributo(pedido: {
    tributo: string;
    base: string | number;
    aliquota: string | number;
  }): Promise<CalculoTributo> {
    return this.pedir<CalculoTributo>("/v1/tributario/calcular", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tributo: pedido.tributo,
        base: String(pedido.base),
        aliquota: String(pedido.aliquota),
      }),
    });
  }

  /** `GET /v1/tributario/codigos/{grupo}` — códigos oficiais do grupo. */
  codigosFiscais(grupo: string, tag = "CST"): Promise<{ tag: string; grupo: string; codigos: string[] }> {
    return this.pedir(`/v1/tributario/codigos/${encodeURIComponent(grupo)}?tag=${tag}`);
  }

  /** `GET /v1/tributario/grupos` — grupos de código disponíveis (lista). */
  gruposFiscais(tag = "CST"): Promise<string[]> {
    return this.pedir<string[]>(`/v1/tributario/grupos?tag=${tag}`);
  }

  /** `POST /v1/nfe/inutilizacao` — inutiliza faixa de numeração. `cStat 102` = homologada. */
  inutilizarNumeracao(pedido: {
    uf: string;
    ano: string;
    serie: number;
    numero_inicial: number;
    numero_final: number;
    justificativa: string;
    modelo?: string;
    ambiente?: "homologacao" | "producao";
  }): Promise<NfeInutilizacao> {
    return this.pedir<NfeInutilizacao>("/v1/nfe/inutilizacao", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/nfe/{chave}/danfe` — PDF do DANFE; só documento autorizado. */
  async danfeNfe(chave: string): Promise<ArrayBuffer> {
    const resposta = await this.http(`${this.baseUrl}/v1/nfe/${encodeURIComponent(chave)}/danfe`, {
      headers: this.cabecalhos(),
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.arrayBuffer();
  }
}
