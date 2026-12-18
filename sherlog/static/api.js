async function fail(response) {
  let detail = response.statusText || "Request failed";
  try {
    const body = await response.json();
    if (body && typeof body.detail === "string" && body.detail) detail = body.detail;
  } catch {
    /* non-JSON error body */
  }
  const error = new Error(detail);
  error.status = response.status;
  error.detail = detail;
  throw error;
}

export async function get(path) {
  const response = await fetch(path);
  if (!response.ok) await fail(response);
  return response.json();
}

export async function post(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) await fail(response);
  if (response.status === 204) return null;
  return response.json();
}

export async function upload(path, formData) {
  const response = await fetch(path, { method: "POST", body: formData });
  if (!response.ok) await fail(response);
  return response.json();
}
