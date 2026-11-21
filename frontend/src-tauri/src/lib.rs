mod backend_http;
mod backend_ipc;
mod backend_operation;
mod backend_origin;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let client = backend_http::BackendHttpClient::new();
    tauri::Builder::default()
        .manage(client)
        .invoke_handler(tauri::generate_handler![backend_ipc::backend_request])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
