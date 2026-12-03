"""
Rotas do cadastro de clientes e da emissão avulsa.

Ficam separadas de `servidor.py` para o arquivo principal não virar um bloco
único. A função `registrar` recebe o app já criado e o auxiliar de renderização.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from fastapi import FastAPI, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from nfse import armazenamento_config as ac
from nfse.clientes import (
    BancoLocal,
    Cliente,
    ErroCadastro,
    RepositorioClientes,
    RepositorioEmissoes,
)
from nfse.eventos import MOTIVOS_SUBSTITUICAO, ErroEvento, dados_para_correcao, validar_justificativa
from nfse.planilha import LinhaFaturamento, somente_digitos
from nfse.servico import OpcoesEmissao, montar_emissor

from .sessao import ESTADO, LoteEmAndamento

CAMPOS_TEXTO = [
    "razao_social", "email", "logradouro", "numero", "complemento",
    "bairro", "cod_municipio", "uf", "cep", "telefone", "observacao",
    "valor_recorrente", "descricao_recorrente",
]


def caminho_banco():
    return ac.diretorio_dados() / "dados.db"


def repositorio_clientes() -> RepositorioClientes:
    return RepositorioClientes(BancoLocal(caminho_banco()))


def repositorio_emissoes() -> RepositorioEmissoes:
    return RepositorioEmissoes(BancoLocal(caminho_banco()))


def registrar(app: FastAPI, pagina, config_tolerante) -> None:
    # ------------------------------------------------------------------
    # Lista e edição
    # ------------------------------------------------------------------
    @app.get("/clientes", response_class=HTMLResponse)
    def listar_clientes(requisicao: Request, busca: str = "", filtro: str = "ativos",
                        apenas_ativos: str = ""):
        if apenas_ativos in ("1", "true", "on"):      # endereço antigo, ainda aceito
            filtro = "ativos"
        todos = repositorio_clientes().listar(busca=busca)
        grupos = _grupos_de_clientes(todos)
        filtro = filtro if filtro in grupos else "ativos"
        return pagina(
            requisicao, "clientes.html",
            clientes=grupos[filtro], contagem={k: len(v) for k, v in grupos.items()},
            filtro=filtro, busca=busca,
        )

    @app.get("/clientes/novo", response_class=HTMLResponse)
    def novo_cliente(requisicao: Request):
        return pagina(requisicao, "cliente_form.html", cliente=None, erro=None)

    @app.get("/clientes/editar/{documento}", response_class=HTMLResponse)
    def editar_cliente(requisicao: Request, documento: str):
        cliente = repositorio_clientes().buscar(documento)
        if cliente is None:
            return RedirectResponse("/clientes", status_code=303)
        return pagina(requisicao, "cliente_form.html", cliente=cliente, erro=None,
                      **_historico_do_cliente(cliente.documento))

    @app.post("/clientes", response_class=HTMLResponse)
    async def salvar_cliente(requisicao: Request):
        formulario = await requisicao.form()
        dados = {campo: str(formulario.get(campo, "") or "").strip() for campo in CAMPOS_TEXTO}
        try:
            dia_recorrente = int(str(formulario.get("dia_emissao_recorrente", "") or "0").strip())
        except ValueError:
            dia_recorrente = 0
        cliente = Cliente(
            documento=somente_digitos(formulario.get("documento", "")),
            ativo=formulario.get("ativo") in ("on", "true", "1"),
            receber_por_email=formulario.get("receber_por_email") in ("on", "true", "1"),
            dia_emissao_recorrente=dia_recorrente,
            **dados,
        )
        try:
            repositorio_clientes().salvar(cliente)
        except ErroCadastro as exc:
            # Cliente que já existe continua com cara de "editar" (e suas abas).
            if existente := repositorio_clientes().buscar(cliente.documento):
                cliente.criado_em = existente.criado_em
            return pagina(requisicao, "cliente_form.html", cliente=cliente, erro=str(exc),
                          **_historico_do_cliente(cliente.documento))
        return RedirectResponse("/clientes?salvo=true", status_code=303)

    @app.post("/clientes/chave/{documento}")
    async def alternar_chave(requisicao: Request, documento: str):
        """Liga/desliga `ativo` ou `receber_por_email` sem recarregar a página."""
        formulario = await requisicao.form()
        coluna = str(formulario.get("coluna", ""))
        valor = str(formulario.get("valor", "")) in ("1", "true", "on")

        repo = repositorio_clientes()
        cliente = repo.buscar(documento)
        if cliente is None:
            return JSONResponse({"ok": False, "mensagem": "Cliente não encontrado."}, 404)

        # Marcar para receber sem e-mail cadastrado não faria nada de útil.
        if coluna == "receber_por_email" and valor and not cliente.email:
            return JSONResponse(
                {"ok": False, "mensagem": "Cadastre um e-mail para este cliente primeiro."}, 400
            )
        try:
            repo.definir_chave(documento, coluna, valor)
        except ErroCadastro as exc:
            return JSONResponse({"ok": False, "mensagem": str(exc)}, 400)
        return JSONResponse({"ok": True, "coluna": coluna, "valor": valor})

    @app.post("/clientes/excluir/{documento}")
    def excluir_cliente(documento: str):
        repositorio_clientes().excluir(documento)
        return RedirectResponse("/clientes", status_code=303)

    # ------------------------------------------------------------------
    # Compartilhar entre máquinas
    # ------------------------------------------------------------------
    @app.get("/clientes/exportar")
    def exportar_clientes():
        conteudo = json.dumps(repositorio_clientes().exportar(), ensure_ascii=False, indent=2)
        nome = f"clientes-{datetime.now():%Y%m%d}.json"
        return Response(
            conteudo,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{nome}"'},
        )

    @app.post("/clientes/importar", response_class=HTMLResponse)
    async def importar_clientes(requisicao: Request, arquivo: UploadFile):
        try:
            registros = json.loads((await arquivo.read()).decode("utf-8"))
            if not isinstance(registros, list):
                raise ValueError("O arquivo deve conter uma lista de clientes.")
        except (json.JSONDecodeError, ValueError, UnicodeDecodeError) as exc:
            return pagina(requisicao, "clientes.html",
                          **_lista_completa(),
                          erro=f"Arquivo inválido: {exc}")

        criados, atualizados, erros = repositorio_clientes().importar(registros)
        return pagina(
            requisicao, "clientes.html",
            **_lista_completa(),
            resultado_importacao={"criados": criados, "atualizados": atualizados, "erros": erros},
        )

    # ------------------------------------------------------------------
    # Nota avulsa
    # ------------------------------------------------------------------
    @app.get("/avulsa", response_class=HTMLResponse)
    def tela_avulsa(requisicao: Request, documento: str = "", substituir: str = ""):
        correcao = _dados_da_correcao(substituir) if substituir else None
        if isinstance(correcao, str):
            return pagina(requisicao, "erro.html", titulo="Não dá para corrigir esta nota",
                          mensagem=correcao)
        clientes = repositorio_clientes().listar(apenas_ativos=True)
        if correcao:
            documento = correcao["tomador"]["documento"]
        no_cadastro = any(c.documento == somente_digitos(documento) for c in clientes)
        return pagina(
            requisicao, "avulsa.html",
            clientes=clientes,
            selecionado=somente_digitos(documento),
            # Tomador fora do cadastro: os campos de "Outro tomador" já vêm da nota original.
            novo=correcao["tomador"] if correcao and not no_cadastro else None,
            competencia_padrao=(correcao or {}).get("competencia") or date.today().strftime("%Y-%m"),
            correcao=correcao,
            motivos_substituicao=MOTIVOS_SUBSTITUICAO,
            trabalho=ESTADO.trabalho.resumo(),
        )

    @app.post("/avulsa/emitir")
    async def emitir_avulsa(requisicao: Request):
        formulario = await requisicao.form()
        config = config_tolerante()
        if pendencias := config.pendencias():
            return JSONResponse(
                {"ok": False, "mensagem": "Configuração incompleta: " + " ".join(pendencias)}, 400
            )

        from .servidor import _conflito_de_maquina, _mensagem_conflito
        if outra := _conflito_de_maquina(config):
            return JSONResponse({"ok": False, "mensagem": _mensagem_conflito(config, outra)}, 409)

        cliente, salvar_novo = _tomador_da_nota(formulario)
        if isinstance(cliente, str):
            return JSONResponse({"ok": False, "mensagem": cliente}, 400)

        codigos = _codigos_da_nota(formulario)
        if isinstance(codigos, str):
            return JSONResponse({"ok": False, "mensagem": codigos}, 400)

        try:
            valor = Decimal(str(formulario.get("valor", "")).replace(".", "").replace(",", "."))
            if valor <= 0:
                raise InvalidOperation
        except (InvalidOperation, ValueError):
            return JSONResponse({"ok": False, "mensagem": "Valor inválido."}, 400)

        descricao = " ".join(str(formulario.get("descricao", "")).split())
        if not descricao:
            return JSONResponse({"ok": False, "mensagem": "Descreva o serviço prestado."}, 400)

        try:
            competencia = datetime.strptime(
                str(formulario.get("competencia", "")), "%Y-%m"
            ).date().replace(day=1)
        except ValueError:
            return JSONResponse({"ok": False, "mensagem": "Competência inválida."}, 400)

        substituicao = None
        if chave_antiga := str(formulario.get("substituir", "")).strip():
            correcao = _dados_da_correcao(chave_antiga)
            if isinstance(correcao, str):
                return JSONResponse({"ok": False, "mensagem": correcao}, 409)
            motivo = str(formulario.get("subst_motivo", "99"))
            if motivo not in MOTIVOS_SUBSTITUICAO:
                return JSONResponse({"ok": False, "mensagem": "Escolha o motivo da correção."}, 400)
            justificativa = str(formulario.get("subst_justificativa", "")).strip()
            if justificativa:
                try:
                    justificativa = validar_justificativa(justificativa)
                except ErroEvento as exc:
                    return JSONResponse({"ok": False, "mensagem": str(exc)}, 400)
            substituicao = {"chave": chave_antiga, "motivo": motivo, "justificativa": justificativa,
                            "n_nfse": correcao.get("n_nfse", "")}

        dry_run = str(formulario.get("modo", "simular")) != "emitir"
        if not dry_run and config.ambiente == "producao":
            from .servidor import CONFIRMACAO_PRODUCAO
            if str(formulario.get("confirmacao", "")).strip().upper() != CONFIRMACAO_PRODUCAO:
                return JSONResponse({
                    "ok": False,
                    "mensagem": f'Para emitir em produção, digite exatamente "{CONFIRMACAO_PRODUCAO}".',
                }, 400)

        linha = LinhaFaturamento(
            numero_linha=1,                      # nota avulsa: não vem de planilha
            documento_tomador=cliente.documento,
            razao_social=cliente.razao_social,
            email=cliente.email,
            valor_servico=valor.quantize(Decimal("0.01")),
            descricao=descricao,
            extras=cliente.extras_para_dps(),
            enviar_email=cliente.receber_por_email,
            codigo_tributacao_nacional=codigos[0] if codigos else None,
            codigo_tributacao_municipal=codigos[1] if codigos else None,
            substituicao=substituicao,
        )

        if salvar_novo and not dry_run:
            # Só cria (e só na emissão de verdade): nunca sobrescreve um cadastro.
            repo = repositorio_clientes()
            if repo.buscar(cliente.documento) is None:
                repo.salvar(cliente)

        try:
            ESTADO.trabalho.iniciar(
                montar=lambda: montar_emissor(
                    config.para_configuracao(), config.para_configuracao_email()
                ),
                linhas=[linha],
                # A nota corrigida pode repetir cliente/valor/descrição da antiga:
                # a trava contra nota em dobro não vale para ela.
                opcoes=OpcoesEmissao(competencia=competencia, dry_run=dry_run,
                                     reemitir=substituicao is not None),
                ambiente=config.ambiente,
                ao_autorizar=_ao_autorizar_avulsa(config.ambiente, substituicao),
            )
        except LoteEmAndamento as exc:
            return JSONResponse({"ok": False, "mensagem": str(exc)}, 409)

        return JSONResponse({"ok": True, "total": 1, "dry_run": dry_run})


def _ao_autorizar_avulsa(ambiente: str, substituicao: dict | None):
    """Registra no histórico e, na correção, marca a nota antiga como substituída."""
    from .servidor import _registrar_no_historico

    registrar = _registrar_no_historico(ambiente)

    def ao_autorizar(registro: dict) -> None:
        registrar(registro)
        if substituicao and registro.get("chave_acesso"):
            nova = f"nº {registro['n_nfse']}" if registro.get("n_nfse") else "nova"
            repositorio_emissoes().marcar_situacao(
                substituicao["chave"], "substituida",
                f"Corrigida pela NFS-e {nova}. "
                + MOTIVOS_SUBSTITUICAO.get(substituicao["motivo"], "")
                + (f": {substituicao['justificativa']}" if substituicao.get("justificativa") else ""),
                substituida_por=registro["chave_acesso"],
            )

    return ao_autorizar


def _dados_da_correcao(chave: str) -> dict | str:
    """Dados da nota a corrigir, ou a mensagem dizendo por que não dá."""
    from .servidor import ErroNotaArquivada, _arquivos_da_nota, _carregar_config_tolerante

    nota = repositorio_emissoes().buscar(chave)
    if nota is None:
        return "Nota não encontrada no histórico."
    if (nota.get("situacao") or "autorizada") != "autorizada":
        return "Esta nota já foi cancelada ou corrigida antes — não dá para corrigir de novo."
    config = _carregar_config_tolerante()
    if (nota.get("ambiente") or "producao") != config.ambiente:
        return "Esta nota é de outro modo (teste/real). Mude o modo em Configuração para corrigi-la."
    try:
        xml, _ = _arquivos_da_nota(chave)
        dados = dados_para_correcao(xml.read_bytes())
    except (ErroNotaArquivada, OSError, ValueError):
        return "O XML desta nota não foi encontrado na pasta de notas — não dá para montar a correção."
    dados["chave"] = chave
    dados["n_nfse"] = dados.get("n_nfse") or nota.get("n_nfse") or ""
    try:
        dados["valor_br"] = f"{Decimal(dados['valor']):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (InvalidOperation, ValueError):
        dados["valor_br"] = ""
    return dados


def _grupos_de_clientes(clientes: list[Cliente]) -> dict[str, list[Cliente]]:
    """As abas da lista de clientes."""
    return {
        "ativos": [c for c in clientes if c.ativo],
        "mensais": [c for c in clientes if c.ativo and c.recorrente],
        "inativos": [c for c in clientes if not c.ativo],
        "todos": clientes,
    }


def _lista_completa() -> dict:
    todos = repositorio_clientes().listar()
    grupos = _grupos_de_clientes(todos)
    return {"clientes": todos, "contagem": {k: len(v) for k, v in grupos.items()},
            "filtro": "todos", "busca": ""}


def _historico_do_cliente(documento: str) -> dict:
    """Notas e recibos do cliente, para as abas da ficha."""
    from .rotas_recibos import repositorio_recibos  # importe tardio: evita ciclo

    if not somente_digitos(documento):
        return {"notas": [], "recibos": []}
    return {
        "notas": repositorio_emissoes().listar(documento=documento),
        "recibos": repositorio_recibos().listar(documento=documento),
    }


def _tomador_da_nota(formulario) -> tuple[Cliente | str, bool]:
    """Cliente do cadastro ou tomador digitado na hora.

    Devolve (cliente, salvar_no_cadastro) ou (mensagem de erro, False).
    """
    if str(formulario.get("tipo_tomador", "cadastro")) != "novo":
        cliente = repositorio_clientes().buscar(str(formulario.get("documento", "")))
        if cliente is None:
            return "Escolha um cliente da lista (ou marque \"Outro tomador\" para digitar um).", False
        if not cliente.ativo:
            return f"{cliente.razao_social} está inativo no cadastro. Reative-o em Clientes.", False
        return cliente, False

    def campo(nome: str) -> str:
        return " ".join(str(formulario.get(f"novo_{nome}", "")).split())

    email = campo("email")
    cliente = Cliente(
        documento=campo("documento"),
        razao_social=campo("razao_social"),
        email=email,
        logradouro=campo("logradouro"),
        numero=campo("numero"),
        complemento=campo("complemento"),
        bairro=campo("bairro"),
        cod_municipio=somente_digitos(campo("cod_municipio")),
        uf=campo("uf").upper(),
        cep=somente_digitos(campo("cep")),
        telefone=campo("telefone"),
        receber_por_email=bool(email),
    )
    try:
        cliente.validar()
    except ErroCadastro as exc:
        return f"Confira o tomador: {exc}", False
    salvar = str(formulario.get("novo_salvar", "")) in ("1", "true", "on")
    return cliente, salvar


def _codigos_da_nota(formulario) -> tuple[str, str] | None | str:
    """Códigos de serviço escolhidos para esta nota.

    None = o formulário não mandou os campos, vale o da Configuração.
    Texto = mensagem de erro.
    """
    if "servico_ctribnac" not in formulario:
        return None
    nacional = somente_digitos(str(formulario.get("servico_ctribnac", "")))
    if len(nacional) != 6:
        return ("O código de tributação nacional tem 6 dígitos (ex.: 17.03.03 → 170303). "
                "Copie do portal gov.br, na nota que você já emite para este serviço.")
    municipal = somente_digitos(str(formulario.get("servico_ctribmun", "")))[-3:]
    if municipal and len(municipal) != 3:
        return "O código complementar municipal tem 3 dígitos (ex.: 001) ou fica vazio."
    return nacional, municipal
