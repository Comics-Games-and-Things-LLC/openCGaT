import * as React from "react";
import POSClient, {TerminalReader, TerminalStatus} from "../POSClient";

import ConnectionInfo from "./ConnectionInfo/ConnectionInfo";
// @ts-ignore
import Readers from "./Forms/Readers";
import PaymentForm from "./Forms/PaymentForm";

import {ICart} from "../interfaces";
import {RootState, useAppDispatch} from "../store";
import {markCartCompleteAndRefresh, updatePOSCart} from "../reducers/cartSlice";
import {useSelector} from "react-redux";

interface IPOSPaymentProps {
    base_url: string;
    cart: ICart;
}

const POSPayment: React.FunctionComponent<IPOSPaymentProps> = (props): JSX.Element => {
    const client = React.useMemo(() => new POSClient(props.base_url), [props.base_url]);
    const readerStorageKey = `pos_terminal_reader:${props.base_url}`;
    const dispatch = useAppDispatch();
    const errors = useSelector((state: RootState) => state.cart.errors);

    const [readers, setReaders] = React.useState<TerminalReader[]>([]);
    const [selectedReaderId, setSelectedReaderId] = React.useState<string | null>(
        () => window.localStorage.getItem(readerStorageKey)
    );
    const [loadingReaders, setLoadingReaders] = React.useState(true);
    const [readerError, setReaderError] = React.useState("");
    const [workFlowInProgress, setWorkflowInProgress] = React.useState<string | null>(null);
    const [activePaymentId, setActivePaymentId] = React.useState<number | null>(null);
    const activePaymentIdRef = React.useRef<number | null>(null);
    const [paymentState, setPaymentState] = React.useState<TerminalStatus["state"] | null>(null);
    const [paymentMessage, setPaymentMessage] = React.useState("");
    const [testCardNumber, setTestCardNumber] = React.useState("");
    const [testPaymentMethod, setTestPaymentMethod] = React.useState("4242424242424242");

    const selectedReader = readers.find((reader) => reader.id === selectedReaderId) || null;

    React.useEffect(() => {
        let mounted = true;
        setLoadingReaders(true);
        client.listReaders()
            .then(({readers: loadedReaders}) => {
                if (!mounted) return;
                setReaders(loadedReaders);
                setSelectedReaderId((currentReaderId) =>
                    currentReaderId && loadedReaders.some((reader) => reader.id === currentReaderId)
                        ? currentReaderId
                        : null
                );
                setReaderError("");
            })
            .catch((error: unknown) => {
                if (mounted) setReaderError(error instanceof Error ? error.message : String(error));
            })
            .finally(() => {
                if (mounted) setLoadingReaders(false);
            });
        return () => {
            mounted = false;
        };
    }, [client]);

    React.useEffect(() => {
        if (selectedReaderId) {
            window.localStorage.setItem(readerStorageKey, selectedReaderId);
        } else {
            window.localStorage.removeItem(readerStorageKey);
        }
    }, [readerStorageKey, selectedReaderId]);

    React.useEffect(() => () => {
        activePaymentIdRef.current = null;
    }, []);

    const runWorkflow = async (workflowName: string, workflowFn: () => Promise<void>) => {
        setWorkflowInProgress(workflowName);
        setPaymentMessage("");
        try {
            await workflowFn();
        } catch (error) {
            setPaymentMessage(error instanceof Error ? error.message : String(error));
        } finally {
            setWorkflowInProgress(null);
            dispatch(updatePOSCart());
        }
    };

    const pollPaymentStatus = async (paymentId: number) => {
        while (activePaymentIdRef.current === paymentId) {
            let status: TerminalStatus;
            try {
                status = await client.getStatus(props.cart.id, paymentId);
            } catch (error) {
                if (activePaymentIdRef.current !== paymentId) return;
                setPaymentMessage(error instanceof Error ? error.message : String(error));
                await new Promise((resolve) => window.setTimeout(resolve, 1500));
                continue;
            }
            if (activePaymentIdRef.current !== paymentId) return;

            setPaymentState(status.state);
            if (status.state === "succeeded") {
                activePaymentIdRef.current = null;
                setActivePaymentId(null);
                setPaymentMessage("");
                dispatch(updatePOSCart());
                return;
            }
            if (status.state === "failed") {
                setPaymentMessage(status.message || "Card payment failed. Retry or cancel the payment.");
                return;
            }
            if (status.state === "canceled") {
                activePaymentIdRef.current = null;
                setActivePaymentId(null);
                setPaymentMessage("Payment canceled.");
                dispatch(updatePOSCart());
                return;
            }
            if (status.message) setPaymentMessage(status.message);
            await new Promise((resolve) => window.setTimeout(resolve, 1500));
        }
    };

    const collectCardPayment = async () => {
        if (!props.cart?.id) throw new Error("Select a cart before taking payment.");
        if (!selectedReader || selectedReader.status !== "online") {
            throw new Error("Select an online reader before taking a card payment.");
        }
        const amountInput = document.getElementById("id_payment_amount") as HTMLInputElement | null;
        if (!amountInput) throw new Error("Payment amount is unavailable.");
        const amount = Number(amountInput.value);
        if (!Number.isFinite(amount) || amount <= 0) throw new Error("Enter a valid payment amount.");

        const {payment_id: paymentId} = await client.startCharge(props.cart.id, amount, selectedReader.id);
        activePaymentIdRef.current = paymentId;
        setActivePaymentId(paymentId);
        setPaymentState("in_progress");

        if (selectedReader.simulated) {
            const cardNumber = testCardNumber.replace(/\D/g, "") || testPaymentMethod;
            try {
                await client.simulate(props.cart.id, paymentId, cardNumber);
            } catch (error) {
                setPaymentMessage(error instanceof Error ? error.message : String(error));
            }
        }
        await pollPaymentStatus(paymentId);
    };

    const retryCardPayment = async () => {
        const paymentId = activePaymentIdRef.current;
        if (paymentId === null) return;
        setPaymentState("in_progress");
        setPaymentMessage("");
        await client.retry(props.cart.id, paymentId);
        await pollPaymentStatus(paymentId);
    };

    const cancelPayment = async () => {
        const paymentId = activePaymentIdRef.current;
        if (paymentId === null) return;
        setWorkflowInProgress("cancelPayment");
        try {
            await client.cancel(props.cart.id, paymentId);
            activePaymentIdRef.current = null;
            setActivePaymentId(null);
            setPaymentState("canceled");
            setPaymentMessage("Payment canceled.");
            dispatch(updatePOSCart());
        } catch (error) {
            if (activePaymentIdRef.current === paymentId) {
                setPaymentMessage(error instanceof Error ? error.message : String(error));
            }
        } finally {
            setWorkflowInProgress(null);
        }
    };

    const collectCashPayment = async () => {
        const amountInput = document.getElementById("id_payment_amount") as HTMLInputElement | null;
        if (!amountInput) throw new Error("Payment amount is unavailable.");
        await client.payCash(Number(amountInput.value), props.cart.id);
    };

    const submitCart = async () => {
        await client.payCash(0, props.cart.id);
    };

    const workflowDisabled = Boolean(activePaymentId !== null || workFlowInProgress || errors.length > 0);

    return <div>
        <ConnectionInfo
            reader={selectedReader}
            onClickClear={() => setSelectedReaderId(null)}
            clearDisabled={activePaymentId !== null}
        />
        {!selectedReader && <Readers
            readers={readers}
            selectedReaderId={selectedReaderId}
            onSelectReader={setSelectedReaderId}
            loading={loadingReaders}
            error={readerError}
            disabled={activePaymentId !== null}
        />}
        {paymentMessage && <div role={paymentState === "failed" ? "alert" : "status"}>{paymentMessage}</div>}
        {paymentState === "in_progress" && <div role="status">Waiting for the reader payment to finish...</div>}
        <PaymentForm
            workFlowDisabled={workflowDisabled}
            cashOnly={!selectedReader || selectedReader.status !== "online"}
            onClickCollectCardPayments={() => runWorkflow("collectPayment", collectCardPayment)}
            onClickCollectCashPayments={() => runWorkflow("collectCashPayment", collectCashPayment)}
            onClickSubmit={() => runWorkflow("submitCart", submitCart)}
            onClickComplete={() => dispatch(markCartCompleteAndRefresh())}
            onClickCancelPayment={cancelPayment}
            onClickRetryPayment={() => runWorkflow("retryPayment", retryCardPayment)}
            onChangeTestPaymentMethod={setTestPaymentMethod}
            onChangeTestCardNumber={setTestCardNumber}
            cancelablePayment={activePaymentId !== null && workFlowInProgress !== "cancelPayment"}
            retryablePayment={paymentState === "failed" && workFlowInProgress === null}
            usingSimulator={Boolean(selectedReader?.simulated)}
            cart={props.cart}
        />
    </div>;
};

export default POSPayment;