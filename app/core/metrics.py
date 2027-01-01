"""Métricas no formato de exposição do Prometheus, sem dependência nova.

Por que à mão e não `prometheus-client`: o projeto teria de adicionar dependência nova (regra 11)
para expor **quatro** métricas. O formato de texto é estável e pequeno
(`# HELP` / `# TYPE` / `amostra valor`), e o ADR 0002 já fixou o critério: só entra dependência
quando o custo de não ter supera o de manter.

Decisões que os testes fixam:

- **Rótulo de rota é o *template* (`/v1/emissoes/{invoice_id}`), nunca o caminho cru.** Um label
  por UUID é a definição de cardinalidade explosiva: cresce sem limite e derruba o scraper.
- **Nenhum rótulo de tenant.** Além da cardinalidade, tenant em métrica é dado de cliente exposto
  num endpoint de infraestrutura.
- **O próprio `/metrics` não é contado** — senão o scrape polui a série.
- Estatística de latência é histograma de **faixas fixas**: p95 sai daí sem guardar cada amostra.
"""

from __future__ import annotations

import threading
from collections import defaultdict
from dataclasses import dataclass, field

#: Faixas do histograma de duração, em segundos. Fixas: bucket é contrato, não configuração
#: por requisição. Cobrem o alvo de 300 ms em mock com folga para a cauda.
FAIXAS_SEGUNDOS: tuple[float, ...] = (0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.0, 5.0)

#: Rota usada quando não há template (404, erro antes do roteamento).
ROTA_DESCONHECIDA = "<sem rota>"


def renderizar_estado(*, dlq: dict[str, int], pendentes: int, revogacoes_por_registrar: int) -> str:
    """Séries de estado consultadas no scrape (DLQ, faturas em processamento e revogações por registrar).

    Ficam fora do `Registro` porque não são contadores de processo: são fotografias do banco. Se
    ficassem no registro, um scrape antigo continuaria aparecendo como estado atual.
    """
    linhas = [
        "# HELP opennotas_dlq_itens Itens na fila morta por status.",
        "# TYPE opennotas_dlq_itens gauge",
    ]
    for status, quantidade in sorted(dlq.items()):
        linhas.append(f'opennotas_dlq_itens{{status="{status}"}} {quantidade}')
    linhas.append("# HELP opennotas_emissao_pendentes Faturas em processamento (emissão em voo).")
    linhas.append("# TYPE opennotas_emissao_pendentes gauge")
    linhas.append(f"opennotas_emissao_pendentes {pendentes}")
    linhas.append(
        "# HELP opennotas_revogacoes_por_registrar Empresas com acesso já revogado e a trilha por completar."
    )
    linhas.append("# TYPE opennotas_revogacoes_por_registrar gauge")
    linhas.append(f"opennotas_revogacoes_por_registrar {revogacoes_por_registrar}")
    return "\n".join(linhas) + "\n"


def renderizar_avisos(
    *,
    certificados: dict[int, int],
    contingencia: dict[tuple[str, str], int],
    lacunas: int | None,
    series_com_erro: int | None,
    avisos_perdidos: int,
) -> str:
    """Séries do que os avisos proativos acompanham. Sem rótulo de tenant: só limiar, modelo e situação.

    `lacunas` é a contagem da última rodada diária do worker; sem rodada, a série fica sem amostra (não é zero).
    """
    linhas = [
        "# HELP opennotas_certificados_vencendo Certificados A1 ativos no limiar de dias (1 inclui os vencidos).",
        "# TYPE opennotas_certificados_vencendo gauge",
    ]
    for limiar, quantidade in certificados.items():
        linhas.append(f'opennotas_certificados_vencendo{{limiar="{limiar}"}} {quantidade}')
    linhas.append(
        "# HELP opennotas_contingencia_pendentes Documentos em contingência ainda sem desfecho."
    )
    linhas.append("# TYPE opennotas_contingencia_pendentes gauge")
    for (modelo, situacao), quantidade in sorted(contingencia.items()):
        linhas.append(
            f'opennotas_contingencia_pendentes{{modelo="{modelo}",situacao="{situacao}"}} {quantidade}'
        )
    linhas.append(
        "# HELP opennotas_numeracao_lacunas Faixas de numeração abertas há mais de 24 h (rodada diária)."
    )
    linhas.append("# TYPE opennotas_numeracao_lacunas gauge")
    if lacunas is not None:
        linhas.append(f"opennotas_numeracao_lacunas {lacunas}")
    linhas.append(
        "# HELP opennotas_numeracao_series_com_erro Séries que a última rodada não conseguiu processar."
    )
    linhas.append("# TYPE opennotas_numeracao_series_com_erro gauge")
    if series_com_erro is not None:
        linhas.append(f"opennotas_numeracao_series_com_erro {series_com_erro}")
    linhas.append(
        "# HELP opennotas_avisos_de_servico_perdidos_total Avisos `servico.degradado` não gravados (teto ou erro)."
    )
    linhas.append("# TYPE opennotas_avisos_de_servico_perdidos_total counter")
    linhas.append(f"opennotas_avisos_de_servico_perdidos_total {avisos_perdidos}")
    return "\n".join(linhas) + "\n"


@dataclass(slots=True)
class _Serie:
    """Contador + histograma de uma combinação de rótulos."""

    total: int = 0
    soma_segundos: float = 0.0
    por_faixa: list[int] = field(default_factory=lambda: [0] * len(FAIXAS_SEGUNDOS))

    def observar(self, segundos: float) -> None:
        self.total += 1
        self.soma_segundos += segundos
        # Só a primeira faixa que comporta a amostra: `renderizar` acumula. Contar em todas as faixas
        # aqui e acumular lá somava duas vezes e o bucket passava do total (`le=5` > `count`).
        for indice, limite in enumerate(FAIXAS_SEGUNDOS):
            if segundos <= limite:
                self.por_faixa[indice] += 1
                break


class Registro:
    """Registro em memória, protegido por lock.

    Em memória e por processo, como o registro de circuitos (§47): com N instâncias, cada uma
    expõe a própria série e o Prometheus soma na consulta. Não é estado de negócio.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._series: dict[tuple[str, str, str], _Serie] = defaultdict(_Serie)
        self._eventos: dict[tuple[str, str], int] = defaultdict(int)
        self._emissoes: dict[tuple[str, str], int] = defaultdict(int)
        self._recusas_de_servico: dict[str, int] = defaultdict(int)

    def observar(self, *, metodo: str, rota: str, status: int, segundos: float) -> None:
        chave = (metodo.upper(), rota or ROTA_DESCONHECIDA, str(status))
        with self._lock:
            self._series[chave].observar(segundos)

    def registrar_emissao(self, *, autorizador: str, resultado: str) -> None:
        """Conta emissões por autorizador e desfecho.

        Sem rótulo de tenant pela mesma razão das rotas: cardinalidade e dado de cliente.
        `resultado` é um conjunto fechado (`autorizada`, `rejeitada`, `indisponivel`, `ambigua`,
        `local`) para o alerta poder ser escrito sem adivinhação.
        """
        chave = (autorizador or "desconhecido", resultado or "desconhecido")
        with self._lock:
            self._emissoes[chave] += 1

    def registrar_recusa_de_servico(self, *, motivo: str) -> None:
        """Toda credencial de serviço recusada, inclusive a que não entrou na trilha. `motivo`: conjunto fechado (`ChaveRecusada`)."""
        with self._lock:
            self._recusas_de_servico[motivo] += 1

    def registrar_evento(self, *, tipo: str, cstat: str) -> None:
        """Conta eventos de NF-e por tipo e `cStat`.

        Rótulos fechados: `tipo` é código oficial (`110111`, `110110`) e `cstat` é código do leiaute — sem
        chave de acesso, sem tenant.
        """
        chave = (tipo or "desconhecido", cstat or "desconhecido")
        with self._lock:
            self._eventos[chave] += 1

    def eventos(self) -> dict[tuple[str, str], int]:
        with self._lock:
            return dict(self._eventos)

    def emissoes(self) -> dict[tuple[str, str], int]:
        with self._lock:
            return dict(self._emissoes)

    def limpar(self) -> None:
        """Zera tudo. Existe para isolamento entre testes."""
        with self._lock:
            self._series.clear()
            self._emissoes.clear()
            self._recusas_de_servico.clear()

    def series(self) -> dict[tuple[str, str, str], _Serie]:
        with self._lock:
            return {
                chave: _Serie(s.total, s.soma_segundos, list(s.por_faixa))
                for chave, s in self._series.items()
            }

    def renderizar(self) -> str:
        """Formato de exposição do Prometheus (text/plain; version=0.0.4)."""
        linhas: list[str] = []

        linhas.append("# HELP opennotas_http_requisicoes_total Requisições HTTP por rota e status.")
        linhas.append("# TYPE opennotas_http_requisicoes_total counter")
        linhas.append("# HELP opennotas_http_duracao_segundos Duração das requisições HTTP.")
        linhas.append("# TYPE opennotas_http_duracao_segundos histogram")

        for (metodo, rota, status), serie in sorted(self.series().items()):
            rotulos = f'metodo="{metodo}",rota="{rota}",status="{status}"'
            linhas.append(f"opennotas_http_requisicoes_total{{{rotulos}}} {serie.total}")

        for (metodo, rota, status), serie in sorted(self.series().items()):
            rotulos = f'metodo="{metodo}",rota="{rota}",status="{status}"'
            acumulado = 0
            for indice, limite in enumerate(FAIXAS_SEGUNDOS):
                acumulado += serie.por_faixa[indice]
                linhas.append(
                    f'opennotas_http_duracao_segundos_bucket{{{rotulos},le="{limite:g}"}} {acumulado}'
                )
            linhas.append(
                f'opennotas_http_duracao_segundos_bucket{{{rotulos},le="+Inf"}} {serie.total}'
            )
            linhas.append(
                f"opennotas_http_duracao_segundos_sum{{{rotulos}}} {serie.soma_segundos:.6f}"
            )
            linhas.append(f"opennotas_http_duracao_segundos_count{{{rotulos}}} {serie.total}")

        linhas.append("# HELP opennotas_emissao_total Emissões por autorizador e desfecho.")
        linhas.append("# TYPE opennotas_emissao_total counter")
        for (autorizador, resultado), valor in sorted(self.emissoes().items()):
            linhas.append(
                f'opennotas_emissao_total{{autorizador="{autorizador}",resultado="{resultado}"}} {valor}'
            )

        linhas.append(
            "# HELP opennotas_servico_recusas_total Credenciais de serviço recusadas por motivo."
        )
        linhas.append("# TYPE opennotas_servico_recusas_total counter")
        with self._lock:
            recusas = sorted(self._recusas_de_servico.items())
        for motivo, valor in recusas:
            linhas.append(f'opennotas_servico_recusas_total{{motivo="{motivo}"}} {valor}')

        return "\n".join(linhas) + "\n"


#: Registro único do processo.
registro = Registro()
