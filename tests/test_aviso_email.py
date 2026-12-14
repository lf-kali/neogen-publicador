"""Avisos por e-mail com SMTP falso (sem rede)."""
import smtplib
from datetime import datetime, time, timedelta, timezone

import pytest

import aviso_email as a
import fila
import publicar as p
from relatorio import Evento
from test_publicar import POST, montar, png, rodar  # noqa: F401  (fixture)


class SMTPFalso:
    enviados: list = []
    logins: list = []
    falhar_login = False

    def __init__(self, host, porta, timeout=None):
        self.host, self.porta = host, porta

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, usuario, senha):
        if SMTPFalso.falhar_login:
            raise smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")
        SMTPFalso.logins.append((self.host, self.porta, usuario, senha))

    def send_message(self, msg):
        SMTPFalso.enviados.append(msg)


@pytest.fixture
def smtp(monkeypatch):
    SMTPFalso.enviados, SMTPFalso.logins, SMTPFalso.falhar_login = [], [], False
    monkeypatch.setattr(smtplib, "SMTP_SSL", SMTPFalso)
    monkeypatch.setattr(smtplib, "SMTP", SMTPFalso)
    monkeypatch.setenv("SMTP_USUARIO", "publicador@gmail.com")
    monkeypatch.setenv("SMTP_SENHA", "senha-de-app-secreta")
    monkeypatch.setenv("AVISO_EMAIL_PARA", "dono@exemplo.com")
    return SMTPFalso


def test_sem_configuracao_nao_envia(monkeypatch):
    assert not a.configurado()
    assert "não configurado" in a.enviar("x", "y")


def test_envia_pelo_gmail_com_ssl(smtp):
    assert a.enviar("Assunto", "Corpo") is None
    assert smtp.logins == [("smtp.gmail.com", 465, "publicador@gmail.com", "senha-de-app-secreta")]
    msg = smtp.enviados[0]
    assert msg["To"] == "dono@exemplo.com" and msg["Subject"] == "Assunto"


def test_falha_no_envio_nao_derruba_e_nao_mostra_senha(smtp, capsys):
    smtp.falhar_login = True
    a.avisar("Assunto", "Corpo")
    out = capsys.readouterr().out
    assert "e-mail não enviado" in out and "senha-de-app-secreta" not in out


def test_email_de_publicacao_tem_rede_link_e_hora():
    quando = datetime(2026, 12, 15, 22, 0, 30, tzinfo=timezone.utc)   # 19:00 em Brasília
    assunto, corpo = a.email_publicacao("2026-12-15-dica", [
        Evento("2026-12-15-dica", "instagram", True, "https://instagram.com/p/X", quando),
        Evento("2026-12-15-dica", "facebook", False, "facebook: (#100) sem permissão", quando),
    ])
    assert assunto == "⚠ Publicado em parte: 2026-12-15-dica"
    assert "✔ Instagram: publicado às 15/12/2026 19:00" in corpo and "https://instagram.com/p/X" in corpo
    assert "✘ Facebook: falhou às 15/12/2026 19:00" in corpo and "(#100) sem permissão" in corpo


def test_publicar_manda_um_email_por_post(rodar, smtp):  # noqa: F811
    drive = montar([{"id": "A", "name": "2026-12-10-a"}], post_json=POST, imagens={"01.png": png()})
    codigo, _, _, _ = rodar(drive, redes=["instagram", "facebook"])
    assert codigo == 0 and len(smtp.enviados) == 1
    msg = smtp.enviados[0]
    assert msg["Subject"] == "✔ Publicado: 2026-12-10-a (Instagram, Facebook)"
    corpo = msg.get_content()
    assert "https://instagram.example/p/1" in corpo and "https://facebook.example/p/1" in corpo


def test_publicar_manda_email_de_falha(rodar, smtp):  # noqa: F811
    drive = montar([{"id": "A", "name": "a"}], post_json=POST, imagens={"01.png": png()})
    codigo, _, _, _ = rodar(drive, falhar=("instagram",))
    assert codigo == 1 and smtp.enviados[0]["Subject"] == "✘ Falhou: a"
    assert "falha simulada" in smtp.enviados[0].get_content()


def test_nada_publicado_nao_manda_email(rodar, smtp):  # noqa: F811
    drive = montar([{"id": "A", "name": "a"}], post_json=None)
    rodar(drive)
    assert smtp.enviados == []


# ------------------------------------------------------------ véspera ---

GRADE = fila.ler_grade("seg 19:00, qua 12:00, sex 21:00, sab 20:00")
QUINTA = datetime(2026, 12, 17, 12, 7, tzinfo=fila.TZ)   # véspera da sexta 18/12 21:00


def _item(pid, quando, props=None):
    post = p.Post(pasta={"id": pid, "name": pid, "appProperties": props or {}}, legenda="x", midias=["01.png"])
    return p.Item(post=post, arquivos={}, hash_json="h1", quando=quando)


def test_vagas_vazias_de_amanha():
    vazias = p.vagas_vazias([], GRADE, QUINTA)
    assert [fila.formatar(v) for v in vazias] == ["sex 18/12 21:00"]


def test_vaga_ocupada_por_reserva_ou_publicar_em_nao_conta():
    sexta = datetime(2026, 12, 18, 21, 0, tzinfo=fila.TZ)
    assert p.vagas_vazias([_item("A", sexta)], GRADE, QUINTA) == []
    # mesmo minuto escrito em UTC também ocupa
    assert p.vagas_vazias([_item("A", sexta.astimezone(timezone.utc))], GRADE, QUINTA) == []
    # post inválido (mesmo post.json que já falhou) não ocupa a vaga
    invalido = _item("B", sexta, {"pub_invalido": "h1"})
    assert len(p.vagas_vazias([invalido], GRADE, QUINTA)) == 1
    # post em outro horário do mesmo dia não ocupa a vaga
    assert len(p.vagas_vazias([_item("C", sexta.replace(hour=10))], GRADE, QUINTA)) == 1


def test_dia_sem_vaga_amanha_nao_avisa():
    domingo = datetime(2026, 12, 13, 12, 7, tzinfo=fila.TZ)   # amanhã é seg: tem vaga
    terca = datetime(2026, 12, 15, 12, 7, tzinfo=fila.TZ)     # amanhã é qua: tem vaga
    quarta = datetime(2026, 12, 16, 12, 7, tzinfo=fila.TZ)    # amanhã é qui: sem vaga
    assert len(p.vagas_vazias([], GRADE, domingo)) == 1
    assert len(p.vagas_vazias([], GRADE, terca)) == 1
    assert p.vagas_vazias([], GRADE, quarta) == []


def test_vespera_por_main_avisa_vaga_vazia_e_nao_marca(rodar, smtp, capsys):  # noqa: F811
    grade = fila.ler_grade("seg/ter/qua/qui/sex/sab/dom 07:00")   # sempre há vaga amanhã
    codigo, drive, _, cli = rodar(montar([]), grade=grade, args=("--vespera",))
    assert codigo == 0 and drive.marcas == [] and cli["instagram"].chamadas == []
    assert smtp.enviados[0]["Subject"].startswith("Vaga vazia amanhã:")
    assert "07:00" in smtp.enviados[0]["Subject"]


def test_vespera_com_vaga_reservada_nao_avisa(rodar, smtp):  # noqa: F811
    grade = fila.ler_grade("seg/ter/qua/qui/sex/sab/dom 07:00")
    amanha = datetime.combine(datetime.now(fila.TZ).date() + timedelta(days=1), time(7, 0), tzinfo=fila.TZ)
    pasta = {"id": "A", "name": "a", "appProperties": {"fila_vaga": amanha.isoformat(),
                                                        "fila_grade": grade.assinatura}}
    codigo, drive, _, _ = rodar(montar([pasta], post_json=POST, imagens={"01.png": png()}),
                                grade=grade, args=("--vespera",))
    assert codigo == 0 and smtp.enviados == [] and drive.marcas == []


def test_vespera_sem_grade(rodar, smtp, capsys):  # noqa: F811
    codigo, _, _, _ = rodar(montar([]), args=("--vespera",))
    assert codigo == 0 and smtp.enviados == [] and "GRADE_HORARIOS vazia" in capsys.readouterr().out


# ------------------------------------------ destinatário fora do log ---

def test_workflows_leem_email_so_de_secrets():
    """Repositório público: variable aparece no log do Actions; secret vira ***."""
    from pathlib import Path
    import re
    workflows = Path(__file__).resolve().parent.parent / ".github" / "workflows"
    vistos = set()
    for yml in workflows.glob("*.yml"):
        texto = yml.read_text()
        assert "vars.AVISO_EMAIL_PARA" not in texto, yml.name
        for nome, origem in re.findall(r"^\s*(AVISO_EMAIL_PARA|SMTP_USUARIO|SMTP_SENHA):\s*\$\{\{\s*(\w+)\.", texto, re.M):
            assert origem == "secrets", f"{yml.name}: {nome} vem de {origem}"
            vistos.add((yml.name, nome))
    for wf in ("publicar.yml", "vespera.yml"):
        assert (wf, "AVISO_EMAIL_PARA") in vistos


def test_sucesso_nao_mostra_destinatario(smtp, capsys):
    a.avisar("✔ Publicado: post", "corpo")
    out = capsys.readouterr().out
    assert "e-mail enviado" in out and "dono@exemplo.com" not in out and "publicador@gmail.com" not in out


@pytest.mark.parametrize("erro", [
    lambda: smtplib.SMTPRecipientsRefused({"dono@exemplo.com": (550, b"5.1.1 dono@exemplo.com does not exist")}),
    lambda: smtplib.SMTPSenderRefused(553, b"sender rejected", "publicador@gmail.com"),
    lambda: smtplib.SMTPDataError(550, b"Message rejected for <dono@exemplo.com>"),
])
def test_erro_de_envio_nao_mostra_enderecos_nem_senha(smtp, monkeypatch, capsys, erro):
    def falha(self, msg):
        raise erro()
    monkeypatch.setattr(SMTPFalso, "send_message", falha)
    a.avisar("✘ Falhou: post", "corpo")
    out = capsys.readouterr().out
    assert "e-mail não enviado" in out and "<e-mail>" in out
    assert "@" not in out and "senha-de-app-secreta" not in out


def test_endereco_qualquer_em_mensagem_e_mascarado():
    assert a.sem_enderecos("falhou para fulano.tal+x@dominio.com.br agora") == "falhou para <e-mail> agora"


def test_sem_secret_publica_e_avisa_uma_vez_so_com_o_nome(rodar, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv("SMTP_USUARIO", "publicador@gmail.com")
    monkeypatch.setenv("SMTP_SENHA", "senha-de-app-secreta")   # AVISO_EMAIL_PARA ausente
    pastas = [{"id": "A", "name": "a"}, {"id": "B", "name": "b"}]
    codigo, _, _, cli = rodar(montar(pastas, post_json=POST, imagens={"01.png": png()}))
    out = capsys.readouterr().out
    assert codigo == 0 and len(cli["instagram"].chamadas) == 2
    assert out.count("e-mail não configurado (falta AVISO_EMAIL_PARA): envio pulado") == 1
    assert "@" not in out


def test_vespera_sem_secret_nao_falha(rodar, capsys):  # noqa: F811
    grade = fila.ler_grade("seg/ter/qua/qui/sex/sab/dom 07:00")
    codigo, _, _, _ = rodar(montar([]), grade=grade, args=("--vespera",))
    out = capsys.readouterr().out
    assert codigo == 0 and "## Véspera" in out
    assert "falta SMTP_USUARIO, SMTP_SENHA, AVISO_EMAIL_PARA" in out and "e-mail enviado" not in out
