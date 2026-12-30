const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');

function renderPOSPayment({readers = [], savedReaderId = null, activePaymentId = null} = {}) {
    const source = fs.readFileSync(path.join(__dirname, 'POSPayment.tsx'), 'utf8');
    const code = ts.transpileModule(source, {
        compilerOptions: {jsx: ts.JsxEmit.React, module: ts.ModuleKind.CommonJS},
    }).outputText;
    const state = [];
    let stateIndex = 0;
    const ReaderList = () => null;
    const ConnectionInfo = () => null;
    const PaymentForm = () => null;
    const react = {
        __esModule: true,
        createElement: (type, props, ...children) => ({type, props: {...props, children}}),
        useMemo: callback => callback(),
        useRef: initial => ({current: initial}),
        useState: initial => {
            const index = stateIndex++;
            if (!(index in state)) {
                state[index] = index === 0 ? readers : index === 5 ? activePaymentId :
                    typeof initial === 'function' ? initial() : initial;
            }
            return [state[index], value => {
                state[index] = typeof value === 'function' ? value(state[index]) : value;
            }];
        },
        useEffect: () => {},
    };
    const modules = {
        react,
        '../POSClient': {__esModule: true, default: class POSClient {}},
        './ConnectionInfo/ConnectionInfo': {__esModule: true, default: ConnectionInfo},
        './Forms/Readers': {__esModule: true, default: ReaderList},
        './Forms/PaymentForm': {__esModule: true, default: PaymentForm},
        '../store': {useAppDispatch: () => () => {}},
        '../reducers/cartSlice': {markCartCompleteAndRefresh: () => {}, updatePOSCart: () => {}},
        'react-redux': {useSelector: selector => selector({cart: {errors: []}})},
    };
    const localStorage = {
        getItem: () => savedReaderId,
        setItem: () => {},
        removeItem: () => {},
    };
    const exports = {};
    vm.runInNewContext(code, {
        exports,
        require: name => modules[name],
        window: {localStorage, setTimeout},
        document: {},
    });
    const render = () => {
        stateIndex = 0;
        return exports.default({base_url: '/pos/', cart: {id: 1}});
    };
    const children = () => render().props.children;
    return {
        children,
        readerList: () => children().find(child => child && child.type === ReaderList),
        connection: () => children().find(child => child && child.type === ConnectionInfo),
    };
}

const reader = {id: 'reader-1', status: 'online'};

test('shows terminal readers when no reader is selected', () => {
    assert.ok(renderPOSPayment({readers: [reader]}).readerList());
});

test('hides terminal readers after selection and restores them when cleared', () => {
    const view = renderPOSPayment({readers: [reader]});
    view.readerList().props.onSelectReader(reader.id);
    assert.equal(view.readerList(), undefined);

    view.connection().props.onClickClear();
    assert.ok(view.readerList());
});

test('hides terminal readers for a restored selection', () => {
    const view = renderPOSPayment({readers: [reader], savedReaderId: reader.id});
    assert.equal(view.readerList(), undefined);
});

test('keeps terminal readers visible when the saved reader is unavailable', () => {
    const view = renderPOSPayment({readers: [], savedReaderId: reader.id});
    assert.ok(view.readerList());
});

test('keeps the selection cleared and disables clearing during an active payment', () => {
    const view = renderPOSPayment({
        readers: [reader],
        savedReaderId: reader.id,
        activePaymentId: 42,
    });
    assert.equal(view.readerList(), undefined);
    assert.equal(view.connection().props.clearDisabled, true);
});