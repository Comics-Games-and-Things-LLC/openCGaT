import * as React from "react";
import {FormEvent, useCallback, useEffect, useRef, useState} from "react";
import {Table} from 'react-bootstrap';
import CartRow from "./CartRow";
import {ICart, IOtherLine, IRowProps} from "../interfaces";
import {useAppDispatch} from "../store";
import getCookie from "./get_cookie";
import {setPOSDiscountCode, updateCart, updatePOSAndChangeToCartID} from "../reducers/cartSlice";
import {round_up_change} from "./Forms/PaymentForm";

export interface ICartBodyProps {
    cart: ICart;
    full: boolean;
    pos: boolean;
    showCost?: boolean;
}


const CartBody: React.FunctionComponent<ICartBodyProps> = (props: ICartBodyProps): JSX.Element => {
    var dispatch = useAppDispatch();

    let type_header = null
    let partner_header = null
    let subtotal_header = null


    let show_status_col = props.cart.show_status_col && props.full && (!props.pos || !props.cart.open)
    let show_cost_col = props.showCost && props.pos

    let num_empty_cols = props.pos ? 2 : 4;
    if (show_status_col) {
        num_empty_cols++;
    }
    if (show_cost_col) {
        num_empty_cols++;
    }

    let remaining_balance = props.cart.final_total ?
        Number(props.cart.final_total) - Number(props.cart.total_paid) : Number(props.cart.estimated_total);


    const balance_string = "$" + (round_up_change(remaining_balance.toFixed(2)))
    const balance_label = remaining_balance >= 0 ? "Balance" : "Change";

    const has_final_total = props.cart.final_total != null
    const total_label = has_final_total ? "Final Total" : "Estimated Total";
    const total_string = "$" + Number(has_final_total ? props.cart.final_total : props.cart.estimated_total).toFixed(2);

    const has_final_tax = props.cart.final_tax != null
    const tax_label = has_final_tax ? "Final Tax" : "Estimated Tax";
    const tax_string = "$" + Number(has_final_tax ? props.cart.final_tax : props.cart.estimated_tax).toFixed(2);

    const is_shipping_required = props.cart.is_shipping_required;
    const has_final_shipping = props.cart.final_ship != null
    const shipping_string = has_final_shipping ? "$" + (Number(props.cart.final_ship).toFixed(2)) : "Needs Address";

    const subtotal_string = "$" + (Number(props.cart.subtotal).toFixed(2))
    const cancelled_string = Number(props.cart.cancelled_amount) > 0 ?
        "$" + (Number(props.cart.total_paid).toFixed(2)) : null;

    const total_paid_string = "$" + (Number(props.cart.total_paid).toFixed(2))
    const cash_paid_string = "$" + (Number(props.cart.cash_paid).toFixed(2))

    let cost_estimate = 0;

    if (props.full) {
        partner_header = <th> Partner </th>
        type_header = <th scope="col">Type</th>
        subtotal_header = <th> Subtotal </th>
    }

    let content = props.cart.loaded ?
        <p>Items in your cart will appear here.</p> :
        <i className="fas fa-spinner fa-pulse"></i>


    let count = 0
    if (props.cart.lines?.length > 0) {
        content = <Table className={"checkout-table w-full"}>
            <thead>
            <tr>
                <th>Item</th>
                {!props.pos ? <>
                    {type_header}
                    {partner_header}
                </> : <></>}

                {show_status_col ? <th>Status</th> : <></>}
                <th>#</th>
                <th>Price</th>
                {show_cost_col ? <th>Cost</th> : <></>}
                {subtotal_header}
                {props.cart.open ?
                    <th>Remove</th> : <></>
                }
            </tr>
            </thead>
            <tbody>
            {props.cart.lines.map((line: IRowProps) => {
                count += line.quantity
                cost_estimate += line.estimated_cost
                return (
                    <CartRow
                        key={`${props.cart.id}-${line.id}`}
                        {...line}
                        cartId={props.cart.id}
                        full={props.full}
                        open={props.cart.open}
                        pos={props.pos}
                        show_status_col={show_status_col}
                        show_cost_col={show_cost_col}
                    />
                )
            })}
            {props.full ? <>
                    <FooterRow label={"Subtotal"} value={subtotal_string}
                               empty_cols={num_empty_cols} remove_col={props.cart.open}/>
                    {is_shipping_required && <FooterRow label={"Shipping"} value={shipping_string}
                                                        empty_cols={num_empty_cols} remove_col={props.cart.open}/>}
                    <FooterRow label={tax_label} value={tax_string}
                               empty_cols={num_empty_cols} remove_col={props.cart.open}/>
                    <FooterRow label={total_label} value={total_string}
                               empty_cols={num_empty_cols} remove_col={props.cart.open}/>
                    {props.pos ? <>
                        {cancelled_string ?
                            <FooterRow label={"Cancelled Amount"} value={cancelled_string}
                                       empty_cols={num_empty_cols} remove_col={props.cart.open}/> : <></>}
                        <FooterRow label={"Total Paid"} value={total_paid_string}
                                   empty_cols={num_empty_cols} remove_col={props.cart.open}/>
                        <FooterRow label={"Cash Paid"} value={cash_paid_string}
                                   empty_cols={num_empty_cols} remove_col={props.cart.open}/>
                        <FooterRow label={balance_label} value={balance_string}
                                   empty_cols={num_empty_cols} remove_col={props.cart.open}/>
                        {show_cost_col ? <>
                            <FooterRow label={"Cost"} value={`$${cost_estimate.toFixed(2)}`}
                                       empty_cols={num_empty_cols} remove_col={props.cart.open}/>
                            <FooterRow label={"Profit"}
                                       value={`$${(Number(props.cart.subtotal) - cost_estimate).toFixed(2)}`}
                                       empty_cols={num_empty_cols} remove_col={props.cart.open}/>
                        </> : <></>}
                    </> : <></>}
                </>
                : null}
            </tbody>
        </Table>
    }
    const codeRef = useRef(null)
    const [code, setCode] = useState("")

    const [codeLoading, setCodeLoading] = useState(false)
    useEffect(() => setCodeLoading(false), [props.cart])
    const handleDiscountCode = useCallback((e?: FormEvent) => {
        if (e) {
            e.preventDefault()
        }
        setCodeLoading(true)
        const code_to_set = code //Cache the value
        setCode(""); // Clear the value for subsequent runs
        if (codeRef.current) { //Clear the discount code field
            codeRef.current.value = "";
        }
        console.log(`Attempting to set code to '${code_to_set}'`)

        if (props.pos) {
            dispatch(setPOSDiscountCode({code: code_to_set})) // This also runs updateCart
            return
        }
        fetch(
            `/cart/code/${code_to_set}/`,
            {
                method: "post",
                body: JSON.stringify({}),
                headers: {"X-CSRFToken": getCookie("csrftoken")},
            }
        ).then(() => {
            return dispatch(updateCart());
        });


    }, [code, codeRef])

    const clearDiscountCode = useCallback(() => {
        setCode("");
        handleDiscountCode();
    }, []);

    const other_items_ready: IOtherLine[] = props.cart.other_items_ready || [];

    const switchToCart = (e: React.MouseEvent<HTMLAnchorElement>, cart_id: number) => {
        e.preventDefault();
        dispatch(updatePOSAndChangeToCartID(cart_id));
    };

    return <div className="w-full">
        {content}
        {props.pos && other_items_ready.length > 0 ? <div className="mt-4 p-2 border-t-2 border-gray-400">
            <h4>Other items ready for this customer</h4>
            <Table className={"checkout-table w-full"}>
                <thead>
                <tr>
                    <th>Cart</th>
                    <th>Item</th>
                    <th>#</th>
                    <th>Paid</th>
                    <th>Release Date</th>
                </tr>
                </thead>
                <tbody>
                {other_items_ready.map((line: IOtherLine) => {
                    let releaseDateDisplay = line.release_date || "";
                    let releaseDateClass = "";
                    if (line.release_date) {
                        const parts = line.release_date.split("-");
                        if (parts.length === 3) {
                            const year = parseInt(parts[0], 10);
                            const month = parseInt(parts[1], 10) - 1;
                            const day = parseInt(parts[2], 10);
                            const releaseDate = new Date(year, month, day);
                            const now = new Date();
                            const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
                            if (releaseDate <= today) {
                                releaseDateClass = "text-primary font-bold";
                            } else {
                                releaseDateClass = "text-warning font-bold";
                            }
                        }
                    }
                    return (
                        <tr key={`other-${line.cart_id}-${line.id}`}>
                            <td>
                                <a href={`#cart-${line.cart_id}`}
                                   onClick={(e) => switchToCart(e, line.cart_id)}>
                                    {line.cart_id}
                                </a>
                            </td>
                            <td>{line.name}</td>
                            <td>{line.quantity}</td>
                            <td>{line.paid ? "Paid" : "Unpaid"}</td>
                            <td className={releaseDateClass}>{releaseDateDisplay}</td>
                        </tr>
                    );
                })}
                </tbody>
            </Table>
        </div> : null}
        {props.full && !props.pos ? <div>
            {props.cart.disclaimer}
        </div> : null}
        <div className="flex justify-end items-center p-2 w-full">
            {props.cart.discount_code || props.cart.discount_code_message ?
                <div className="flex-grow p-2">
                    Discount code: {props.cart.discount_code}
                    {props.cart.discount_code_message ? <React.Fragment>
                        <span className="font-medium font-italic">{props.cart.discount_code_message}</span>
                    </React.Fragment> : ""}
                    {codeLoading ? <i className="fas fa-spinner fa-pulse"></i> :
                        <button className="btn btn-warning" onClick={clearDiscountCode}>Clear</button>
                    }
                </div>
                : ""}
            {props.cart.open ? <div className="flex-grow p-2">
                <form onSubmit={handleDiscountCode}>
                    <label>Code:</label>
                    <input type="text" name="discount_code" ref={codeRef} onChange={(e) => {
                        setCode(e.target.value)
                    }}></input>
                    {codeLoading ? <i className="fas fa-spinner fa-pulse"></i> :
                        <button type="submit" className="btn btn-primary">Apply</button>}

                </form>
            </div> : ""}
        </div>
    </div>
};

export default CartBody

interface ILabelRowProps {
    label: string;
    value: string | number | null;
    empty_cols: number
    remove_col: boolean; // Should we show the remove col (if the cart is open)
}

const FooterRow: React.FunctionComponent<ILabelRowProps> = (props: ILabelRowProps): JSX.Element => {
    return <tr>
        {Array(props.empty_cols).fill(undefined).map((e, i) => <td key={i}></td>)}
        <td>{props.label}</td>
        <td>{props.value}</td>
        {props.remove_col ? <td></td> : <></>}
    </tr>
}