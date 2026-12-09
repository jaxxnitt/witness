package com.acme.orders;

import static org.junit.Assert.*;

import com.acme.orders.audit.AuditLogger;
import com.acme.orders.model.ChargeResult;
import com.acme.orders.model.Order;
import com.acme.orders.payment.PaymentService;
import com.acme.orders.service.OrderService;
import org.junit.Test;

public class OrderServiceTest {
    private final InMemoryOrderRepository repo = new InMemoryOrderRepository();
    private final AuditLogger audit = new AuditLogger();
    private final OrderService svc = new OrderService(repo,
            new PaymentService(r -> new ChargeResult(true, "p"), audit), audit);

    @Test
    public void placedOrderIsPaid() {
        Order o = svc.placeOrder("c-1", 1000, "tok", "k-1");
        assertEquals(Order.Status.PAID, o.getStatus());
        assertEquals(1, repo.rows.size());
    }

    @Test
    public void refundMarksOrderRefunded() {
        Order o = svc.placeOrder("c-1", 1000, "tok", "k-1");
        assertEquals(Order.Status.REFUNDED, svc.refund(o.getId()).getStatus());
    }

    @Test
    public void duplicateIdempotencyKeyReturnsSameOrder() {
        Order a = svc.placeOrder("c-1", 1000, "tok", "k-dup");
        Order b = svc.placeOrder("c-1", 1000, "tok", "k-dup");
        assertEquals(a.getId(), b.getId());
        assertEquals(1, repo.rows.size());
    }

    @Test(expected = IllegalStateException.class)
    public void refundOfRefundedOrderIsRejected() {
        Order o = svc.placeOrder("c-1", 1000, "tok", "k-2");
        svc.refund(o.getId());
        svc.refund(o.getId());
    }
}
