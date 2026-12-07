// Resgate de instância travada.
// O app é de instância única: se a primeira trava, todo clique novo só avisa a travada e
// fecha calado, e "o Auris não abre" até reiniciar o PC. Aqui ela é detectada e, com a
// confirmação do usuário, encerrada para o app abrir de novo.
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering::SeqCst};
use std::time::{Duration, Instant};

/// Pedidos feitos à interface e o último que ela atendeu (via `take_launch`).
static PEDIDO: AtomicU64 = AtomicU64::new(0);
static ATENDIDO: AtomicU64 = AtomicU64::new(0);
static PERGUNTANDO: AtomicBool = AtomicBool::new(false);

pub fn novo_pedido() -> u64 {
    PEDIDO.fetch_add(1, SeqCst) + 1
}

pub fn interface_respondeu() {
    ATENDIDO.fetch_max(PEDIDO.load(SeqCst), SeqCst);
}

/// Espera a interface atender o pedido. Se não atender, pergunta e, com o "sim", chama `reabrir`.
pub fn vigiar(pedido: u64, limite: Duration, reabrir: impl FnOnce()) {
    let ok = || ATENDIDO.load(SeqCst) >= pedido;
    let t = Instant::now();
    while t.elapsed() < limite {
        if ok() {
            return;
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    if ok() || PERGUNTANDO.swap(true, SeqCst) {
        return;
    }
    // se voltou a responder enquanto a pergunta estava na tela, não derruba nada
    if perguntar() && !ok() {
        reabrir();
    }
    PERGUNTANDO.store(false, SeqCst);
}

#[cfg(not(windows))]
fn perguntar() -> bool {
    false
}
#[cfg(not(windows))]
pub fn reiniciar(_args: &[String], _id: &str) {}
#[cfg(not(windows))]
pub fn antes_de_abrir(_args: &[String], _id: &str) {}

#[cfg(windows)]
pub use win::{antes_de_abrir, reiniciar};
#[cfg(windows)]
use win::perguntar;

#[cfg(windows)]
mod win {
    use std::ptr::{null, null_mut};
    use std::time::{Duration, Instant};
    use windows_sys::Win32::Foundation::{CloseHandle, HWND};
    use windows_sys::Win32::System::Threading::{
        CreateMutexW, GetCurrentProcess, OpenProcess, ReleaseMutex, TerminateProcess, WaitForSingleObject, INFINITE, PROCESS_SYNCHRONIZE, PROCESS_TERMINATE,
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        FindWindowW, GetWindowThreadProcessId, MessageBoxW, SendMessageTimeoutW, IDYES, MB_DEFBUTTON2, MB_ICONWARNING, MB_SETFOREGROUND, MB_TOPMOST, MB_YESNO,
        SMTO_NORMAL, WM_NULL,
    };

    const AGUARDAR: &str = "--aguardar=";

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    pub fn perguntar() -> bool {
        let texto = wide(
            "O Auris PDF já está aberto, mas não está respondendo.\n\n\
             Deseja fechá-lo e abrir de novo? Alterações não salvas serão perdidas.",
        );
        let titulo = wide("Auris PDF");
        unsafe {
            MessageBoxW(null_mut(), texto.as_ptr(), titulo.as_ptr(), MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_TOPMOST | MB_SETFOREGROUND) == IDYES
        }
    }

    /// Janela oculta criada pelo tauri-plugin-single-instance na instância aberta.
    fn janela(id: &str) -> HWND {
        let (classe, nome) = (wide(&format!("{id}-sic")), wide(&format!("{id}-siw")));
        unsafe { FindWindowW(classe.as_ptr(), nome.as_ptr()) }
    }

    /// Há uma instância aberta cuja janela não responde dentro do limite?
    fn travada(id: &str, limite_ms: u32) -> bool {
        let h = janela(id);
        !h.is_null() && unsafe { SendMessageTimeoutW(h, WM_NULL, 0, 0, SMTO_NORMAL, limite_ms, null_mut()) } == 0 && !janela(id).is_null()
    }

    /// Encerra os processos do WebView2 deste app (inclusive órfãos): se ficarem, a nova
    /// janela se conecta ao mesmo navegador travado.
    fn encerrar_webview(id: &str) {
        let mut cmd = std::process::Command::new("powershell");
        cmd.args([
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Get-CimInstance Win32_Process -Filter \"Name='msedgewebview2.exe'\" | Where-Object { $_.CommandLine -like \"*\\$env:AURIS_ID\\EBWebView*\" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }",
        ])
        .env("AURIS_ID", id);
        let Ok(mut p) = crate::hidden(&mut cmd).spawn() else { return };
        let t = Instant::now();
        while t.elapsed() < Duration::from_secs(10) {
            if !matches!(p.try_wait(), Ok(None)) {
                return;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        let _ = p.kill();
    }

    /// Chamado antes do Tauri: se a instância aberta travou, oferece encerrá-la.
    pub fn antes_de_abrir(args: &[String], id: &str) {
        // aberto por `reiniciar`: espera a instância antiga sair
        if let Some(pid) = args.iter().find_map(|a| a.strip_prefix(AGUARDAR)).and_then(|p| p.parse().ok()) {
            unsafe {
                let h = OpenProcess(PROCESS_SYNCHRONIZE, 0, pid);
                if !h.is_null() {
                    WaitForSingleObject(h, 10_000);
                    CloseHandle(h);
                }
            }
            return;
        }
        if !travada(id, 8_000) {
            return;
        }
        unsafe {
            // vários PDFs abertos de uma vez: só um processo pergunta, os outros esperam a resposta
            let nome = wide(&format!("{id}-resgate"));
            let trava = CreateMutexW(null(), 0, nome.as_ptr());
            let esperou = WaitForSingleObject(trava, 0) != 0;
            if esperou {
                WaitForSingleObject(trava, INFINITE);
            }
            if travada(id, 1_000) {
                if esperou || !perguntar() {
                    std::process::exit(0);
                }
                // pode ter voltado enquanto a pergunta estava na tela
                if travada(id, 1_000) {
                    let mut pid = 0;
                    GetWindowThreadProcessId(janela(id), &mut pid);
                    let h = if pid != 0 { OpenProcess(PROCESS_TERMINATE | PROCESS_SYNCHRONIZE, 0, pid) } else { null_mut() };
                    if !h.is_null() {
                        TerminateProcess(h, 1);
                        WaitForSingleObject(h, 5_000);
                        CloseHandle(h);
                    }
                    encerrar_webview(id);
                }
            }
            ReleaseMutex(trava);
            CloseHandle(trava);
        }
    }

    /// Encerra este processo (interface morta) e abre outro com os mesmos arquivos.
    pub fn reiniciar(args: &[String], id: &str) {
        encerrar_webview(id);
        let Ok(exe) = std::env::current_exe() else { return };
        let novo = std::process::Command::new(exe).arg(format!("{AGUARDAR}{}", std::process::id())).args(args).spawn();
        if novo.is_ok() {
            // direto, sem a limpeza normal, que pode ficar presa no WebView2 travado
            unsafe { TerminateProcess(GetCurrentProcess(), 0) };
        }
    }
}
