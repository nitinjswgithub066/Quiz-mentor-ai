import { getApp, getApps, initializeApp, type FirebaseApp } from "firebase/app";
import { getAuth, type Auth } from "firebase/auth";
import { getFirestore, type Firestore } from "firebase/firestore";
import { webEnv } from "./env";

export function isFirebaseClientConfigured(): boolean {
  return webEnv.isFirebaseConfigured;
}

export function getFirebaseClientApp(): FirebaseApp | null {
  if (!webEnv.isFirebaseConfigured) {
    return null;
  }

  if (getApps().length > 0) {
    return getApp();
  }

  return initializeApp({
    apiKey: webEnv.firebase.apiKey,
    authDomain: webEnv.firebase.authDomain,
    projectId: webEnv.firebase.projectId,
    storageBucket: webEnv.firebase.storageBucket || undefined,
    messagingSenderId: webEnv.firebase.messagingSenderId || undefined,
    appId: webEnv.firebase.appId,
  });
}

export function getFirebaseClientAuth(): Auth | null {
  const app = getFirebaseClientApp();
  return app ? getAuth(app) : null;
}

export function getFirebaseClientDb(): Firestore | null {
  const app = getFirebaseClientApp();
  return app ? getFirestore(app) : null;
}
