package com.acme.orders.payment;

import com.acme.orders.audit.AuditLogger;
import com.acme.orders.model.ChargeRequest;
import com.acme.orders.model.ChargeResult;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

@Service
public class PaymentService {
    private final PaymentGateway gateway;
    private final AuditLogger audit;
    private final Sleeper sleeper;

    @Value("${payments.retry.max-attempts:3}")
    private int maxAttempts;

    public PaymentService(PaymentGateway gateway, AuditLogger audit) {
        this(gateway, audit, Thread::sleep, 3);
    }

    public PaymentService(PaymentGateway gateway, AuditLogger audit, Sleeper sleeper, int maxAttempts) {
        this.gateway = gateway;
        this.audit = audit;
        this.sleeper = sleeper;
        this.maxAttempts = maxAttempts;
    }

    public ChargeResult charge(ChargeRequest request) {
        if (request.amountCents() <= 0) {
            throw new IllegalArgumentException("amount must be positive");
        }
        long backoffMillis = 100;
        ProviderTimeoutException last = null;
        for (int attempt = 1; attempt <= maxAttempts; attempt++) {
            try {
                ChargeResult result = gateway.submit(request);
                audit.record("charge", request.orderId());
                return result;
            } catch (ProviderTimeoutException e) {
                last = e;
                audit.record("charge-timeout", request.orderId());
                try {
                    sleeper.sleep(backoffMillis);
                } catch (InterruptedException ie) {
                    Thread.currentThread().interrupt();
                    throw e;
                }
                backoffMillis *= 2;
            }
        }
        throw last;
    }
}
