import os
import platform
import re
import sqlite3
import subprocess
import time
import urllib.request
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, flash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "chave-extensionista-uninter-2026")
DB_NAME = "ping_comunitario.db"

ALVOS_PADRAO = {
    "rapido": ("8.8.8.8", "https://dns.google"),
    "navegacao": ("www.google.com", "https://www.google.com"),
    "estabilidade": ("1.1.1.1", "https://1.1.1.1"),
}


def init_db():
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS acessos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nome_usuario TEXT NOT NULL,
                data_acesso TEXT NOT NULL,
                hora_acesso TEXT NOT NULL,
                alvo TEXT NOT NULL,
                latencia_ms TEXT NOT NULL,
                perda_pacotes TEXT NOT NULL,
                diagnostico TEXT NOT NULL
            )
            """
        )
        conn.commit()


init_db()


def obter_ip_publico():
    try:
        with urllib.request.urlopen("https://api.ipify.org", timeout=3) as resp:
            ip = resp.read().decode("utf-8").strip()
            return ip if ip else "Não identificado"
    except Exception:
        return "Não identificado"


def classificar_latencia(latencia: str, perda: str):
    if latencia == "Sem resposta" or perda == "100%":
        return (
            "Sem conexão ou bloqueio de resposta: verifique se há internet ativa, "
            "reinicie o roteador ou tente novamente em instantes."
        )
    try:
        valor_ms = float(latencia.replace(" ms", ""))
    except ValueError:
        valor_ms = None

    if valor_ms is not None and valor_ms <= 60 and perda in ("0%", "0.0%"):
        return "Conexão estável: ótima resposta para aulas online, navegação e chamadas."
    elif valor_ms is not None and valor_ms <= 150:
        return "Conexão moderada: funciona bem no dia a dia, mas pode apresentar leve atraso em jogos ou chamadas."
    else:
        return "Oscilação ou lentidão: possível sobrecarga na rede Wi-Fi, muitos dispositivos conectados ou instabilidade do provedor."


def medir_http(url: str, tentativas: int = 3):
    tempos = []
    falhas = 0
    for _ in range(tentativas):
        inicio = time.perf_counter()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                resp.read(64)
            decorrido_ms = (time.perf_counter() - inicio) * 1000
            tempos.append(decorrido_ms)
        except Exception:
            falhas += 1

    if not tempos:
        return "Sem resposta", "100%"

    media_ms = round(sum(tempos) / len(tempos), 1)
    perda_pct = round((falhas / tentativas) * 100)
    return f"{media_ms} ms", f"{perda_pct}%"


def executar_ping(alvo_icmp: str, url_fallback: str, contagem: int = 4):
    sistema = platform.system().lower()
    if sistema == "windows":
        cmd = ["ping", "-n", str(contagem), "-w", "1500", alvo_icmp]
    else:
        cmd = ["ping", "-c", str(contagem), "-W", "2", alvo_icmp]

    latencia = "Sem resposta"
    perda = "100%"

    try:
        resultado = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=10,
            encoding="utf-8",
            errors="replace",
        )
        saida = resultado.stdout + "\n" + resultado.stderr
        latencia, perda = extrair_metricas(saida, sistema)
    except Exception:
        pass

    if latencia == "Sem resposta" or perda == "100%":
        lat_http, perda_http = medir_http(url_fallback)
        if lat_http != "Sem resposta":
            diag = classificar_latencia(lat_http, perda_http) + " (medido via resposta web/HTTP)."
            return lat_http, perda_http, diag

    return latencia, perda, classificar_latencia(latencia, perda)


def extrair_metricas(saida: str, sistema: str):
    perda = "100%"
    if sistema == "windows":
        match_perda = re.search(r"\((\d+)%\s*de perda\)", saida, re.IGNORECASE)
        if not match_perda:
            match_perda = re.search(r"\((\d+)%\s*loss\)", saida, re.IGNORECASE)
        if match_perda:
            perda = f"{match_perda.group(1)}%"

        medias = re.findall(r"M[eé]dia\s*=\s*(\d+)\s*ms", saida, re.IGNORECASE)
        if not medias:
            medias = re.findall(r"Average\s*=\s*(\d+)\s*ms", saida, re.IGNORECASE)
        latencia = f"{medias[-1]} ms" if medias else "Sem resposta"
    else:
        match_perda = re.search(r"(\d+(?:\.\d+)?)%\s*packet loss", saida, re.IGNORECASE)
        if match_perda:
            perda = f"{match_perda.group(1)}%"

        match_rtt = re.search(r"=\s*[\d.]+/([\d.]+)/[\d.]+", saida)
        latencia = f"{match_rtt.group(1)} ms" if match_rtt else "Sem resposta"

    return latencia, perda


def registrar_acesso(nome_usuario, alvo, latencia, perda, diagnostico):
    agora = datetime.now()
    data_str = agora.strftime("%d/%m/%Y")
    hora_str = agora.strftime("%H:%M:%S")
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute(
            """
            INSERT INTO acessos (
                nome_usuario, data_acesso, hora_acesso,
                alvo, latencia_ms, perda_pacotes, diagnostico
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (nome_usuario, data_str, hora_str, alvo, latencia, perda, diagnostico),
        )
        conn.commit()
    return data_str, hora_str


@app.route("/", methods=["GET", "POST"])
def index():
    ultimo_resultado = None
    ip_publico = obter_ip_publico()

    if request.method == "POST":
        nome_usuario = (request.form.get("nome_usuario") or "").strip()
        perfil_teste = (request.form.get("perfil_teste") or "rapido").strip()

        if not nome_usuario:
            flash("Por favor, digite seu nome para registrar o teste.", "erro")
            return redirect(url_for("index"))

        alvo_icmp, url_fallback = ALVOS_PADRAO.get(perfil_teste, ALVOS_PADRAO["rapido"])
        latencia, perda, diagnostico = executar_ping(alvo_icmp, url_fallback)
        data_str, hora_str = registrar_acesso(nome_usuario, alvo_icmp, latencia, perda, diagnostico)

        ultimo_resultado = {
            "nome_usuario": nome_usuario,
            "data_acesso": data_str,
            "hora_acesso": hora_str,
            "ip_publico": ip_publico,
            "latencia_ms": latencia,
            "perda_pacotes": perda,
            "diagnostico": diagnostico,
        }

    return render_template("index.html", resultado=ultimo_resultado, ip_publico=ip_publico)


@app.route("/historico")
def historico():
    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row
        registros = conn.execute(
            "SELECT * FROM acessos ORDER BY id DESC"
        ).fetchall()
    return render_template("historico.html", registros=registros)


if __name__ == "__main__":
    porta = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=porta, debug=True)
