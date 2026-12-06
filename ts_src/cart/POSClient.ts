import getCookie from "./components/get_cookie";

export interface TerminalReader {
    id: string;
    label: string | null;
    status: string;
    device_type: string;
    simulated: boolean;
}

export interface TerminalStatus {
    state: "in_progress" | "succeeded" | "failed" | "canceled";
    message: string;
}

class POSClient {
    private base_url: string;

    constructor(base_url: string) {
        this.base_url = base_url.replace(/\/+$/, "");
    }

    listReaders(): Promise<{readers: TerminalReader[]}> {
        return this.doGet("terminal/readers/");
    }

    startCharge(cart_id: number, amount: number, reader_id: string): Promise<{payment_id: number}> {
        return this.doPost(`${cart_id}/terminal/charge/`, {amount, reader_id});
    }

    getStatus(cart_id: number, payment_id: number): Promise<TerminalStatus> {
        return this.doGet(`${cart_id}/terminal/${payment_id}/status/`);
    }

    retry(cart_id: number, payment_id: number): Promise<{state: string}> {
        return this.doPost(`${cart_id}/terminal/${payment_id}/retry/`, {});
    }

    cancel(cart_id: number, payment_id: number): Promise<{}> {
        return this.doPost(`${cart_id}/terminal/${payment_id}/cancel/`, {});
    }

    simulate(cart_id: number, payment_id: number, card_number?: string): Promise<{state: string}> {
        return this.doPost(`${cart_id}/terminal/${payment_id}/simulate/`, {card_number});
    }

    payCash(amount: number, cart_id: number) {
        return this.doPost(`${cart_id}/cash/`, {amount});
    }

    private url(endpoint: string): string {
        return `${this.base_url}/${endpoint.replace(/^\/+/, "")}`;
    }

    private async handleResponse(response: Response): Promise<any> {
        const text = await response.text();
        if (!response.ok) {
            let message = text || `Request failed (${response.status})`;
            try {
                message = JSON.parse(text).error || message;
            } catch (_) {
                // Keep the response text when the server does not return JSON.
            }
            throw new Error(message);
        }
        return text ? JSON.parse(text) : {};
    }

    private async doGet(endpoint: string): Promise<any> {
        return this.handleResponse(await fetch(this.url(endpoint)));
    }

    private async doPost(endpoint: string, body: object): Promise<any> {
        const response = await fetch(this.url(endpoint), {
            method: "POST",
            body: JSON.stringify(body),
            headers: {
                "Content-Type": "application/json",
                "X-CSRFToken": getCookie("csrftoken"),
            },
        });
        return this.handleResponse(response);
    }
}

export default POSClient;