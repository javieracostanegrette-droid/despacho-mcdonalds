async function verHistorialPedido(ordenId) {
    const token = sessionStorage.getItem("admin_token") || sessionStorage.getItem("clave_admin") || "";
    try {
        const res = await fetch(`${window.location.origin}/pedidos/${encodeURIComponent(ordenId)}/eventos`, {
            headers: { "x-admin-key": token }
        });
        if (!res.ok) {
            alert("No se pudo cargar el historial de auditoría.");
            return;
        }
        const data = await res.json();
        const filas = data.eventos && data.eventos.length
            ? data.eventos.map(ev => `
                <div style="padding:8px 0; border-bottom:1px solid #eee; font-size:13px;">
                    <strong style="color:#0d47a1;">${ev.creado_en}</strong> · 
                    <span>${ev.estado_anterior || "INICIO"} ➔ <b>${ev.estado_nuevo}</b></span><br>
                    <small style="color:#555;">Actor: ${ev.actor} ${ev.detalle ? `(${ev.detalle})` : ""}</small>
                </div>`).join("")
            : `<p style="color:#777; font-size:13px;">Sin eventos registrados aún para este pedido.</p>`;

        let modal = document.getElementById("modal-auditoria-pedido");
        if (!modal) {
            modal = document.createElement("div");
            modal.id = "modal-auditoria-pedido";
            modal.style.cssText = "position:fixed; inset:0; background:rgba(0,0,0,0.6); display:flex; align-items:center; justify-content:center; z-index:9999; padding:15px;";
            document.body.appendChild(modal);
        }
        modal.innerHTML = `
            <div style="background:white; max-width:460px; width:100%; border-radius:12px; padding:20px; max-height:80vh; overflow-y:auto; box-shadow:0 10px 25px rgba(0,0,0,0.25); color:#222;">
                <div style="display:flex; justify-content:space-between; align-items:center; border-bottom:2px solid #f0f0f0; padding-bottom:10px; margin-bottom:10px;">
                    <h3 style="margin:0; font-size:16px;">📋 Auditoría Pedido #${ordenId}</h3>
                    <button onclick="document.getElementById('modal-auditoria-pedido').remove()" style="background:#ef4444; color:white; border:none; border-radius:6px; padding:4px 10px; cursor:pointer; font-weight:bold;">✕</button>
                </div>
                ${filas}
            </div>`;
    } catch (e) {
        alert("Error de red al consultar auditoría.");
    }
}
