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
 * - erro tipado com `codigo` estável (o ERP compara código, nunca mensagem).
 *
 * O contrato completo está em `docs/integrations/dz23.md`.
 */

/** Códigos estáveis do catálogo de erros. Comparar `codigo`, nunca `message`. */
export type CodigoErro =
  | "ESCOPO_INSUFICIENTE"
  | "CERTIFICADO_AUSENTE"
  | "CERTIFICADO_VENCIDO"
  | "MUNICIPIO_NAO_ADERENTE"
  | "NFCE_NAO_SUPORTADA"
  | "NFE_REFORMA_SEM_FONTE"
  | "TRANSMISSAO_NAO_DISPONIVEL"
  | "REPRESENTACAO_BLOQUEADA"
  | "CONTINGENCIA_NAO_SUPORTADA";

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
   * `POST /v1/nfe/gerar` — monta e assina a NF-e e devolve o XML.
   *
   * **Não transmite**: `transmitido` é sempre `false`. Não há rota de transmissão; se o ERP precisar
   * enviar à SEFAZ, isso é responsabilidade dele e exige credenciamento do emitente.
   */
  gerarNfe(pedido: PedidoNfe): Promise<NfeGerada> {
    return this.pedir<NfeGerada>("/v1/nfe/gerar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }
}
