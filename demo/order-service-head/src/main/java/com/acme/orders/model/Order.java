package com.acme.orders.model;

public class Order {
    public enum Status { CREATED, PAID, REFUNDED }

    private final String id;
    private final String customerId;
    private final long amountCents;
    private final String idempotencyKey;
    private Status status = Status.CREATED;

    public Order(String id, String customerId, long amountCents, String idempotencyKey) {
        this.id = id;
        this.customerId = customerId;
        this.amountCents = amountCents;
        this.idempotencyKey = idempotencyKey;
    }

    public String getId() { return id; }
    public String getCustomerId() { return customerId; }
    public long getAmountCents() { return amountCents; }
    public String getIdempotencyKey() { return idempotencyKey; }
    public Status getStatus() { return status; }
    public void setStatus(Status status) { this.status = status; }
}
