//@flow

import * as React from "react";

import Group from "../components/Group/Group.jsx";
import Text from "../components/Text/Text.jsx";
import TextInput from "../components/TextInput/TextInput.jsx";
import Select from "../components/Select/Select.jsx";

const middot = "\u00b7";
const placeholder = "xxxx xxxx xxxx xxxx".replace(/x/g, middot);
const testPaymentMethods = [
  { label: "visa", value: "4242424242424242" },
  { label: "visa_debit", value: "4000056655665556" },
  { label: "mastercard", value: "5555555555554444" },
  { label: "mastercard_debit", value: "5200828282828210" },
  { label: "mastercard_prepaid", value: "5105105105105100" },
  { label: "amex", value: "378282246310005" },
  { label: "amex2", value: "371449635398431" },
  { label: "discover", value: "6011111111111117" },
  { label: "discover2", value: "6011000990139424" },
  { label: "diners", value: "30569309025904" },
  { label: "diners_14digits", value: "36227206271667" },
  { label: "jcb", value: "3530111333300000" },
  { label: "unionpay", value: "6200000000000005" },
  { label: "interac", value: "4506445006931933" },

  // specific responses and errors
  { label: "refund_fail", value: "4000000000000341" },
  { label: "charge_declined", value: "4000000000000002" },
  {
    label: "charge_declined_insufficient_funds",
    value: "4000000000009995",
  },
  { label: "charge_declined_lost_card", value: "4000000000009987" },
  {
    label: "charge_declined_stolen_card",
    value: "4000000000009979",
  },
  {
    label: "charge_declined_expired_card",
    value: "4000000000000069",
  },
  {
    label: "charge_declined_processing_error",
    value: "4000000000000119",
  },
];

class TestPaymentMethods extends React.Component {
  constructor(props) {
    super(props);
    this.state = {
      testCardNumber: "",
      testPaymentMethod: "4242424242424242",
    };
  }

  onChangeTestCardNumber = (testCardNumber) => {
    this.setState({ testCardNumber });
    this.props.onChangeTestCardNumber(testCardNumber);
  };

  onChangeTestPaymentMethod = (testPaymentMethod) => {
    this.setState({ testPaymentMethod });
    this.props.onChangeTestPaymentMethod(testPaymentMethod);
  };

  render() {
    const { testCardNumber, testPaymentMethod } = this.state;
    return (
      <>
        <Group
          spacing={4}
          direction="row"
          alignment={{
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <Text color="dark">Test Card Number</Text>
          <TextInput
            ariaLabel="Test Card Number"
            onChange={this.onChangeTestCardNumber}
            value={testCardNumber}
            placeholder={placeholder}
            maxlength="19"
          />
        </Group>
        <Text color="dark">Test Payment Method</Text>
        <Select
          items={testPaymentMethods}
          value={testPaymentMethod}
          onChange={this.onChangeTestPaymentMethod}
        />
      </>
    );
  }
}

export default TestPaymentMethods;
