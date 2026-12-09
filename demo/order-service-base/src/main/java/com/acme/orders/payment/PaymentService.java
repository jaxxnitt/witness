package com.acme.orders.payment;

import com.acme.orders.audit.AuditLogger;
import com.acme.orders.model.ChargeRequest;
import com.acme.orders.model.ChargeResult;
import org.springframework.stereotype.Service;

@Service
public class PaymentService {
    private final PaymentGateway gateway;
    private final AuditLogger audit;

    public PaymentService(PaymentGateway gateway, AuditLogger audit) {
        this.gateway = gateway;
        this.audit = audit;
    }

    public ChargeResult charge(ChargeRequest request) {
        if (request.amountCents() <= 0) {
            throw new IllegalArgumentException("amount must be positive");
        }
        ChargeResult result = gateway.submit(request);
        audit.record("charge", request.orderId());
        return result;
    }
}
