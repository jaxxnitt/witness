package com.acme.orders;

import static org.junit.Assert.*;

import com.acme.orders.audit.AuditLogger;
import com.acme.orders.model.ChargeRequest;
import com.acme.orders.model.ChargeResult;
import com.acme.orders.payment.PaymentService;
import org.junit.Test;

public class PaymentServiceTest {
    @Test
    public void chargesThroughGateway() {
        AuditLogger audit = new AuditLogger();
        PaymentService svc = new PaymentService(r -> new ChargeResult(true, "p-1"), audit);
        assertTrue(svc.charge(new ChargeRequest("o-1", 500, "tok")).success());
        assertEquals(1, audit.events().size());
    }

    @Test(expected = IllegalArgumentException.class)
    public void rejectsNonPositiveAmount() {
        new PaymentService(r -> new ChargeResult(true, "p"), new AuditLogger())
                .charge(new ChargeRequest("o-1", 0, "tok"));
    }
}
