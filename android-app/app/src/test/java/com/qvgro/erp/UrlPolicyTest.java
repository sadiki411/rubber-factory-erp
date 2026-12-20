package com.qvgro.erp;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class UrlPolicyTest {
    @Test
    public void acceptsOnlyTheExactHttpsOrigin() {
        assertTrue(UrlPolicy.isTrusted("https://erp.dxpolymer.com/"));
        assertTrue(UrlPolicy.isTrusted("https://erp.dxpolymer.com/api/auth/session/"));
        assertTrue(UrlPolicy.isTrusted("https://erp.dxpolymer.com:443/orders?x=1"));
    }

    @Test
    public void rejectsLookalikesAndUnsafeSchemes() {
        assertFalse(UrlPolicy.isTrusted("http://erp.dxpolymer.com/"));
        assertFalse(UrlPolicy.isTrusted("https://evil.erp.dxpolymer.com/"));
        assertFalse(UrlPolicy.isTrusted("https://erp.dxpolymer.com.evil.example/"));
        assertFalse(UrlPolicy.isTrusted("https://user@erp.dxpolymer.com/"));
        assertFalse(UrlPolicy.isTrusted("https://erp.dxpolymer.com:8443/"));
        assertFalse(UrlPolicy.isTrusted("javascript:alert(1)"));
        assertFalse(UrlPolicy.isTrusted("not a url"));
    }
}
