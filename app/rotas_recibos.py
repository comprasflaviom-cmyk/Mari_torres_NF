"""
Recibos de prestação de serviço: PDF para mandar ao cliente, sem Receita.

Nada aqui fala com a Sefin nem mexe na numeração da DPS. O recibo tem
numeração própria (tabela `recibos`) e fica em <pasta das notas>/recibos/AAAA.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from nfse import armazenamento_config as ac
from nfse import sincronizacao
from nfse.armazenamento import limpar_nome
from nfse.clientes import BancoLocal, RepositorioRecibos
from nfse.email_envio import ErroEmail, enviar_documento
from nfse.recibo import MESES, COR_PADRAO, TEXTO_PADRAO, DadosRecibo, ModeloRecibo, gerar_recibo, moeda

from .rotas_clientes import _tomador_da_nota, caminho_banco, repositorio_clientes


def repositorio_recibos() -> RepositorioRecibos:
    return RepositorioRecibos(BancoLocal(caminho_banco()))


def pasta_recibos(config: ac.ConfiguracaoApp, ano: int) -> Path:
    base = Path(config.diretorio_notas) if config.diretorio_notas else ac.diretorio_dados() / "notas"
    return base / "recibos" / str(ano)


def _espelhar_recibo(arquivo: Path, data: str) -> None:
    """Cópia na pasta compartilhada: o outro computador abre o PDF por lá."""
    sinc = sincronizacao.ativo()
    if sinc is None or not sinc.disponivel():
        return
    try:
        destino = sincronizacao.caminho_recibo_espelhado(sinc.pasta, data, arquivo.name)
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(arquivo, destino)
    except OSError:
        pass   # o recibo está salvo aqui; a cópia é acessória


def _arquivo_do_recibo(recibo: dict) -> Path | None:
    """O PDF local ou, se foi gerado em outro computador, a cópia da pasta compartilhada."""
    local = Path(recibo.get("arquivo") or "")
    if recibo.get("arquivo") and local.is_file():
        return local
    sinc = sincronizacao.ativo()
    if sinc and local.name:
        espelhado = sincronizacao.caminho_recibo_espelhado(sinc.pasta, recibo.get("data") or "", local.name)
        if espelhado.is_file():
            return espelhado
    return None


def modelo_recibo(config: ac.ConfiguracaoApp) -> ModeloRecibo:
    """O layout escolhido em Configuração → Recibo (vazio = o padrão)."""
    return ModeloRecibo(
        texto=config.recibo_texto.strip() or TEXTO_PADRAO,
        maiusculas=config.recibo_maiusculas,
        fonte=config.recibo_fonte or "arial",
        cor=config.recibo_cor or COR_PADRAO,
        logo=Path(config.recibo_logo) if config.recibo_logo else None,
        rodape_imagem=Path(config.recibo_rodape_imagem) if config.recibo_rodape_imagem else None,
        rodape_texto=config.recibo_rodape_texto,
        pix=config.recibo_pix,
        mostrar_numero=config.recibo_mostrar_numero,
        aviso_nao_fiscal=config.recibo_aviso_nao_fiscal,
    )


def conferir_imagem(conteudo: bytes):
    """A imagem (PIL, RGBA, no máximo 1600 px) ou None se não for PNG/JPG válido."""
    from io import BytesIO

    from PIL import Image, UnidentifiedImageError

    if not conteudo or len(conteudo) > 8 * 1024 * 1024:
        return None
    try:
        imagem = Image.open(BytesIO(conteudo))
        imagem.load()
    except (UnidentifiedImageError, OSError, ValueError):
        return None
    imagem = imagem.convert("RGBA")
    imagem.thumbnail((1600, 1600))
    return imagem


def guardar_imagem_recibo(conteudo: bytes, nome: str, pasta: Path | None = None) -> Path | None:
    """Confere e guarda como PNG (na pasta do app, ou em `pasta` para a prévia)."""
    imagem = conferir_imagem(conteudo)
    if imagem is None:
        return None
    pasta = pasta or ac.diretorio_dados() / "recibo"
    pasta.mkdir(parents=True, exist_ok=True)
    destino = pasta / f"{nome}.png"
    imagem.save(destino, "PNG")
    return destino


async def modelo_do_formulario(formulario, config: ac.ConfiguracaoApp, pasta_temporaria: Path) -> ModeloRecibo:
    """O layout como está na tela (aba Recibo), sem salvar nada na configuração."""
    def texto(campo: str) -> str:
        return str(formulario.get(campo, "") or "").strip()

    def marcado(campo: str) -> bool:
        return formulario.get(campo) in ("on", "true", "1")

    cor = texto("recibo_cor")
    imagens = {}
    for campo, nome in (("recibo_logo", "logo"), ("recibo_rodape_imagem", "rodape")):
        atual = getattr(config, campo)
        imagens[nome] = None if marcado(f"{campo}_remover") else (Path(atual) if atual else None)
        arquivo = formulario.get(f"{campo}_arquivo")
        if getattr(arquivo, "filename", None):
            nova = guardar_imagem_recibo(await arquivo.read(), nome, pasta_temporaria)
            if nova:
                imagens[nome] = nova
    return ModeloRecibo(
        texto=texto("recibo_texto") or TEXTO_PADRAO,
        maiusculas=marcado("recibo_maiusculas"),
        fonte=texto("recibo_fonte") or "arial",
        cor=cor if re.fullmatch(r"#[0-9a-fA-F]{6}", cor) else COR_PADRAO,
        logo=imagens["logo"],
        rodape_imagem=imagens["rodape"],
        rodape_texto=texto("recibo_rodape_texto"),
        pix=texto("recibo_pix"),
        mostrar_numero=marcado("recibo_mostrar_numero"),
        aviso_nao_fiscal=marcado("recibo_aviso_nao_fiscal"),
    )


def pendencias_recibo(config: ac.ConfiguracaoApp) -> list[str]:
    faltando = []
    if not config.prestador_razao_social.strip():
        faltando.append("o nome da empresa")
    if len(config.prestador_cnpj) != 14:
        faltando.append("o CNPJ")
    return faltando


def registrar(app: FastAPI, pagina, config_tolerante) -> None:
    @app.get("/recibos", response_class=HTMLResponse)
    def tela_recibos(requisicao: Request, documento: str = ""):
        config = config_tolerante()
        return pagina(
            requisicao, "recibos.html",
            config=config,
            clientes=repositorio_clientes().listar(apenas_ativos=True),
            selecionado="".join(c for c in documento if c.isdigit()),
            recibos=repositorio_recibos().listar(),
            hoje=date.today().isoformat(),
            faltando=pendencias_recibo(config),
        )

    @app.post("/recibos/gerar")
    async def gerar(requisicao: Request):
        formulario = await requisicao.form()
        config = config_tolerante()
        if faltando := pendencias_recibo(config):
            return JSONResponse({"ok": False, "mensagem": (
                "Para o recibo sair com os dados da sua empresa, preencha em Configuração → "
                "Empresa: " + " e ".join(faltando) + "."
            )}, 400)

        cliente, salvar_novo = _tomador_da_nota(formulario)
        if isinstance(cliente, str):
            return JSONResponse({"ok": False, "mensagem": cliente}, 400)

        try:
            valor = Decimal(str(formulario.get("valor", "")).replace(".", "").replace(",", "."))
            if valor <= 0:
                raise InvalidOperation
        except (InvalidOperation, ValueError):
            return JSONResponse({"ok": False, "mensagem": "Informe o valor do recibo, ex.: 4.500,00."}, 400)
        valor = valor.quantize(Decimal("0.01"))

        descricao = " ".join(str(formulario.get("descricao", "")).split())
        if not descricao:
            return JSONResponse({"ok": False, "mensagem": "Preencha a que se refere o recibo."}, 400)

        try:
            dia = datetime.strptime(str(formulario.get("data", "")), "%Y-%m-%d").date()
        except ValueError:
            return JSONResponse({"ok": False, "mensagem": "Escolha a data do recibo."}, 400)

        repo = repositorio_recibos()
        numero = repo.criar(cliente.documento, cliente.razao_social, cliente.email,
                            f"{valor:f}", descricao, dia.isoformat(), serie=config.serie_dps)
        rotulo = repo.buscar(numero)["rotulo"]
        pdf = gerar_recibo(DadosRecibo(
            numero=rotulo, data=dia, valor=valor, descricao=descricao,
            tomador_nome=cliente.razao_social, tomador_documento=cliente.documento,
            prestador_nome=config.prestador_razao_social, prestador_documento=config.prestador_cnpj,
            prestador_endereco=config.prestador_endereco,
            prestador_cod_municipio=config.prestador_cod_municipio,
            assinante=config.recibo_assinante,
        ), modelo_recibo(config))
        pasta = pasta_recibos(config, dia.year)
        pasta.mkdir(parents=True, exist_ok=True)
        arquivo = pasta / f"Recibo {rotulo} - {limpar_nome(cliente.razao_social)} - {dia:%m-%Y}.pdf"
        arquivo.write_bytes(pdf)
        _espelhar_recibo(arquivo, dia.isoformat())
        repo.definir_arquivo(numero, str(arquivo))

        if salvar_novo and repositorio_clientes().buscar(cliente.documento) is None:
            repositorio_clientes().salvar(cliente)

        return JSONResponse({
            "ok": True, "numero": numero, "pdf": f"/recibos/{numero}/pdf",
            "email": cliente.email,
            "mensagem": f"Recibo nº {rotulo} gerado.",
        })

    @app.get("/recibos/previa")
    def previa():
        """Recibo de exemplo com o layout salvo."""
        config = config_tolerante()
        return _pdf_de_exemplo(config, modelo_recibo(config))

    @app.post("/recibos/previa")
    async def previa_da_tela(requisicao: Request):
        """Recibo de exemplo com o que está na tela da Configuração, mesmo sem salvar
        (inclusive logo/rodapé recém-escolhidos). Nada é gravado."""
        formulario = await requisicao.form()
        config = config_tolerante()
        with tempfile.TemporaryDirectory() as pasta:
            modelo = await modelo_do_formulario(formulario, config, Path(pasta))
            return _pdf_de_exemplo(config, modelo)

    def _pdf_de_exemplo(config, modelo: ModeloRecibo) -> Response:
        hoje = date.today()
        pdf = gerar_recibo(DadosRecibo(
            numero=f"{config.serie_dps}-0000", data=hoje, valor=Decimal("1500.00"),
            descricao="Prestação de serviço referente ao mês de " + MESES[hoje.month - 1],
            tomador_nome="Cliente Exemplo Ltda", tomador_documento="11222333000181",
            prestador_nome=config.prestador_razao_social or "Sua empresa",
            prestador_documento=config.prestador_cnpj, prestador_endereco=config.prestador_endereco,
            prestador_cod_municipio=config.prestador_cod_municipio, assinante=config.recibo_assinante,
        ), modelo)
        return Response(pdf, media_type="application/pdf",
                        headers={"Content-Disposition": 'inline; filename="previa-recibo.pdf"'})

    @app.get("/recibos/imagem/{tipo}")
    def imagem(tipo: str):
        config = config_tolerante()
        caminho = {"logo": config.recibo_logo, "rodape": config.recibo_rodape_imagem}.get(tipo) or ""
        if not caminho or not Path(caminho).is_file():
            return HTMLResponse("Imagem não configurada.", 404)
        return FileResponse(caminho, media_type="image/png")

    @app.get("/recibos/{numero}/pdf")
    def abrir_pdf(numero: int):
        recibo = repositorio_recibos().buscar(numero)
        arquivo = _arquivo_do_recibo(recibo) if recibo else None
        if arquivo is None:
            return HTMLResponse("Recibo não encontrado na pasta. Ele pode ter sido apagado ou movido.", 404)
        return FileResponse(arquivo, media_type="application/pdf",
                            headers={"Content-Disposition": f'inline; filename="{arquivo.name}"'})

    @app.post("/recibos/{numero}/enviar")
    def enviar(numero: int):
        recibo = repositorio_recibos().buscar(numero)
        if recibo is None:
            return JSONResponse({"ok": False, "mensagem": "Recibo não encontrado."}, 404)
        if not recibo.get("email"):
            return JSONResponse({"ok": False, "mensagem": (
                "Este recibo não tem e-mail de destino. Abra o PDF e envie você mesmo, "
                "ou gere de novo informando o e-mail do cliente."
            )}, 400)
        arquivo = _arquivo_do_recibo(recibo)
        if arquivo is None:
            return JSONResponse({"ok": False, "mensagem": "O PDF deste recibo não está mais na pasta."}, 404)

        config = config_tolerante()
        config_email = config.para_configuracao_email()
        if not all((config_email.servidor, config_email.usuario, config_email.senha,
                    config_email.remetente_email)):
            return JSONResponse({"ok": False, "mensagem": (
                "O e-mail ainda não está configurado. Preencha em Configuração → E-mail: "
                "servidor, usuário, senha e e-mail remetente."
            )}, 400)

        prestador = config.prestador_razao_social
        valor = moeda(Decimal(recibo["valor"]))
        corpo = (
            f"Olá, {recibo['tomador']}!\n\n"
            f"Segue em anexo o recibo nº {recibo['rotulo']}, no valor de R$ {valor}, "
            f"referente a {recibo['descricao'].rstrip('.')}.\n\n"
            "Qualquer dúvida, é só responder este e-mail.\n\n"
            f"Atenciosamente,\n{prestador}\n"
        )
        try:
            resultado = enviar_documento(
                config_email, recibo["email"], f"Recibo nº {recibo['rotulo']} - {prestador}", corpo, arquivo,
            )
        except ErroEmail as exc:
            return JSONResponse({"ok": False, "mensagem": f"Não foi possível enviar: {exc}"}, 502)
        repositorio_recibos().marcar_enviado(numero, recibo["email"])
        return JSONResponse({"ok": True, "mensagem": resultado[:1].upper() + resultado[1:] + "."})
