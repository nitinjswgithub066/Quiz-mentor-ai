import admin from "firebase-admin";
import type { SubsystemHealth } from "@quizmentor/shared";
import { env } from "./env";

let firebaseInitError: string | null = null;

export function getFirebaseApp(): admin.app.App | null {
  if (!env.firebase.configured) {
    return null;
  }

  if (admin.apps.length > 0) {
    return admin.apps[0] ?? null;
  }

  try {
    const app = admin.initializeApp({
      credential: admin.credential.cert({
        projectId: env.firebase.projectId!,
        clientEmail: env.firebase.clientEmail!,
        privateKey: env.firebase.privateKey!,
      }),
    });
    firebaseInitError = null;
    return app;
  } catch (error) {
    firebaseInitError =
      error instanceof Error ? error.message : "Failed to initialize Firebase Admin SDK";
    return null;
  }
}

export function getFirebaseAuth(): admin.auth.Auth | null {
  const app = getFirebaseApp();
  return app ? admin.auth(app) : null;
}

export function getFirestoreDb(): admin.firestore.Firestore | null {
  const app = getFirebaseApp();
  return app ? admin.firestore(app) : null;
}

export function checkFirebaseHealth(): SubsystemHealth {
  if (!env.firebase.configured) {
    return {
      status: "unconfigured",
      configured: false,
      message:
        "Firebase Admin credentials are placeholders or missing in the root .env file.",
    };
  }

  const app = getFirebaseApp();
  if (!app) {
    return {
      status: "unavailable",
      configured: true,
      message: firebaseInitError ?? "Firebase Admin failed to initialize.",
    };
  }

  return {
    status: "healthy",
    configured: true,
    message: "Firebase Admin SDK initialized.",
    details: {
      projectId: env.firebase.projectId,
    },
  };
}
