"""Servidor MCP da API: as mesmas rotas, com a mesma credencial e os mesmos escopos (V7 §10.7).

O servidor não tem regra fiscal nem acesso a dados: cada ferramenta vira uma requisição interna à própria API,
com o `X-API-Key` do chamador. Autenticação, escopo (`leitura`, `emissao`, `recebidos`), isolamento entre
consumidores e tenants, cotas e limite de taxa são, portanto, os da rota, sem segunda implementação para
divergir. A ferramenta de escrita faz duas etapas: a primeira chamada devolve um token de confirmação (uso único,
com validade, amarrado à credencial e aos argumentos) e só a segunda, com o token, executa.
"""
