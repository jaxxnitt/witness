package com.acme.orders.service;

import com.acme.orders.audit.AuditLogger;
import com.acme.orders.model.ChargeRequest;
import com.acme.orders.model.ChargeResult;
import com.acme.orders.model.Order;
import com.acme.orders.payment.PaymentService;
import com.acme.orders.repo.OrderRepository;
import java.util.UUID;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class OrderService {
    private final OrderRepository repository;
    private final PaymentService payments;
    private final AuditLogger audit;

    public OrderService(OrderRepository repository, PaymentService payments, AuditLogger audit) {
        this.repository = repository;
        this.payments = payments;
        this.audit = audit;
    }

    @Transactional
    public Order placeOrder(String customerId, long amountCents, String cardToken, String idempotencyKey) {
        Order order = new Order(UUID.randomUUID().toString(), customerId, amountCents, idempotencyKey);
        repository.save(order);
        ChargeResult result = payments.charge(new ChargeRequest(order.getId(), amountCents, cardToken));
        if (result.success()) {
            order.setStatus(Order.Status.PAID);
        }
        return repository.save(order);
    }

    public Order refund(String orderId) {
        Order order = repository.findById(orderId)
                .orElseThrow(() -> new IllegalArgumentException("unknown order " + orderId));
        order.setStatus(Order.Status.REFUNDED);
        audit.record("refund", orderId);
        return repository.save(order);
    }
}
