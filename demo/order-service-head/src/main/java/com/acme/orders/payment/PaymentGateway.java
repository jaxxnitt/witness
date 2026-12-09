package com.acme.orders.payment;

import com.acme.orders.model.ChargeRequest;
import com.acme.orders.model.ChargeResult;

/** External payment provider. Implementation is wired by the container. */
public interface PaymentGateway {
    ChargeResult submit(ChargeRequest request);
}
