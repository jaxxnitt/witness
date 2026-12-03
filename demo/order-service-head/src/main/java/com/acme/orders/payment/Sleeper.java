package com.acme.orders.payment;

/** Indirection over Thread.sleep so backoff can be tested without waiting. */
public interface Sleeper {
    void sleep(long millis) throws InterruptedException;
}
