package com.acme.orders;

import static org.junit.Assert.*;

import com.acme.orders.audit.AuditLogger;
import com.acme.orders.model.ChargeRequest;
import com.acme.orders.model.ChargeResult;
import com.acme.orders.payment.PaymentService;
import com.acme.orders.payment.ProviderTimeoutException;
import java.util.ArrayList;
import java.util.List;
import org.junit.Test;

public class PaymentRetryTest {
    private final List<Long> sleeps = new ArrayList<>();

    @Test
    public void retriesTimeoutThenSucceeds() {
        int[] calls = {0};
        PaymentService svc = new PaymentService(r -> {
            if (++calls[0] < 3) throw new ProviderTimeoutException("slow");
            return new ChargeResult(true, "p");
        }, new AuditLogger(), sleeps::add, 3);
        assertTrue(svc.charge(new ChargeRequest("o", 100, "t")).success());
        assertEquals(3, calls[0]);
        assertEquals(List.of(100L, 200L), sleeps);
    }

    @Test(expected = ProviderTimeoutException.class)
    public void givesUpAfterMaxAttempts() {
        new PaymentService(r -> { throw new ProviderTimeoutException("down"); },
                new AuditLogger(), sleeps::add, 3).charge(new ChargeRequest("o", 100, "t"));
    }
}
